function EventReceiver(websocket, poller, channels, last_msg, onmessage) {
    var receiver = this;

    // Resolve dynamic WebSocket URL ensuring SSL & host match
    function resolveWsUrl(rawUrl) {
        var proto = (window.location.protocol === 'https:') ? 'wss://' : 'ws://';
        var host = window.location.host;
        if (!rawUrl) return proto + host + '/event/';
        if (rawUrl.indexOf('://') !== -1) {
            var clean = rawUrl.replace(/^wss?:\/\//, '');
            if (window.location.protocol === 'https:') {
                return 'wss://' + clean;
            }
            return rawUrl;
        }
        if (rawUrl.charAt(0) === '/') {
            return proto + host + rawUrl;
        }
        return proto + host + '/' + rawUrl;
    }

    this.websocket_path = resolveWsUrl(websocket);
    this.channels = channels;
    this.last_msg = last_msg || 0;
    this.poller_base = poller;
    this.poller_path = (poller || '/channels/') + channels.join('|');
    if (onmessage)
        this.onmessage = onmessage;

    this.websocket = null;
    this.onwsclose = null;
    this.is_polling = false;
    this.reconnectAttempts = 0;
    this.maxReconnectAttempts = 30;

    var reconnectTimer = null;
    var connectionTimeout = null;
    // True while the page is being navigated away / stored in the bfcache.
    // In that state the browser will tear down the socket for us; we must not
    // treat that as a network failure or try to reconnect.
    var pageInactive = false;

    // Ignore duplicate deliveries (e.g. a long-poll response racing a
    // WebSocket replay after a reconnect).
    function deliver(data) {
        if (!data || !data.message) return;
        if (!data.id || data.id > receiver.last_msg) {
            if (data.id) receiver.last_msg = data.id;
            if (receiver.onmessage) receiver.onmessage(data.message);
        }
    }

    function stopPolling() {
        receiver.is_polling = false;
    }

    function init_poll() {
        if (receiver.is_polling || pageInactive) return;
        receiver.is_polling = true;

        function long_poll() {
            if (!receiver.is_polling || pageInactive) return;
            $.ajax({
                url: receiver.poller_path,
                data: {last: receiver.last_msg},
                success: function (data) {
                    deliver(data);
                    if (receiver.is_polling) long_poll();
                },
                error: function (jqXHR) {
                    if (!receiver.is_polling || pageInactive) return;
                    // 504 is the normal long-poll timeout; retry immediately.
                    if (jqXHR.status === 504) {
                        long_poll();
                    } else {
                        setTimeout(function () {
                            if (receiver.is_polling && !pageInactive) long_poll();
                        }, 3000);
                    }
                },
                dataType: 'json'
            });
        }
        long_poll();
    }

    function clearSocketTimers() {
        if (reconnectTimer) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
        if (connectionTimeout) {
            clearTimeout(connectionTimeout);
            connectionTimeout = null;
        }
    }

    function detachSocket(ws) {
        if (!ws) return;
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        if (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN) {
            try { ws.close(1000, 'pagehide'); } catch (e) {}
        }
    }

    function scheduleReconnect() {
        if (pageInactive) return;
        receiver.reconnectAttempts++;
        if (receiver.reconnectAttempts <= receiver.maxReconnectAttempts) {
            var delay = Math.min(1000 * Math.pow(1.4, receiver.reconnectAttempts), 8000);
            // +/- 25% jitter prevents a reconnect stampede after deploy/restart.
            delay = Math.round(delay * (0.75 + Math.random() * 0.5));
            if (reconnectTimer) clearTimeout(reconnectTimer);
            reconnectTimer = setTimeout(function () {
                reconnectTimer = null;
                connectWs();
            }, delay);
        } else {
            init_poll();
        }
    }

    function connectWs() {
        if (pageInactive) return;
        if (!window.WebSocket) {
            init_poll();
            return;
        }

        try {
            var ws = new WebSocket(receiver.websocket_path);
            receiver.websocket = ws;
            connectionTimeout = setTimeout(function () {
                connectionTimeout = null;
                if (ws.readyState !== WebSocket.OPEN) {
                    try { ws.close(); } catch (e) {}
                    if (receiver.reconnectAttempts >= 3) init_poll();
                }
            }, 5000);

            ws.onopen = function () {
                if (receiver.websocket !== ws) return;
                if (connectionTimeout) {
                    clearTimeout(connectionTimeout);
                    connectionTimeout = null;
                }
                stopPolling();
                receiver.reconnectAttempts = 0;
                // Hide any "disconnected" banner left over from before the
                // reconnect (e.g. after a bfcache restore).
                if (window.jQuery) window.jQuery('.ws-closed').hide();

                ws.send(JSON.stringify({command: 'start-msg', start: receiver.last_msg}));
                ws.send(JSON.stringify({command: 'set-filter', filter: receiver.channels}));
            };

            ws.onmessage = function (e) {
                if (receiver.websocket !== ws) return;
                try {
                    var data = JSON.parse(e.data);
                    if (data && data.status === 'error') {
                        console.error('Event WebSocket error:', data.code, data.message);
                    }
                    deliver(data);
                } catch (err) {
                    console.error('WebSocket message parse error:', err);
                }
            };

            ws.onclose = function (e) {
                if (connectionTimeout) {
                    clearTimeout(connectionTimeout);
                    connectionTimeout = null;
                }
                if (receiver.websocket === ws) receiver.websocket = null;
                if (pageInactive || receiver.websocket !== null) return;
                if (receiver.onwsclose) receiver.onwsclose(e);
                if (e.code !== 1000) scheduleReconnect();
            };

            ws.onerror = function () {
                if (receiver.websocket !== ws) return;
                if (connectionTimeout) {
                    clearTimeout(connectionTimeout);
                    connectionTimeout = null;
                }
                try { ws.close(); } catch (err) {}
            };
        } catch (ex) {
            init_poll();
        }
    }

    function suspendForPageHide() {
        pageInactive = true;
        clearSocketTimers();
        stopPolling();
        var ws = receiver.websocket;
        receiver.websocket = null;
        // Detach handlers before closing so the browser's own bfcache teardown
        // does not fire onwsclose and show a stale "disconnected" warning.
        detachSocket(ws);
    }

    function resumeFromPageShow() {
        pageInactive = false;
        clearSocketTimers();
        stopPolling();
        detachSocket(receiver.websocket);
        receiver.websocket = null;
        receiver.reconnectAttempts = 0;
        // Remove any stale warning if the page was restored from bfcache.
        if (window.jQuery) window.jQuery('.ws-closed').hide();
        connectWs();
    }

    // Pagehide/pageShow handle navigation and browser back-forward cache
    // (bfcache). Chrome aborts WebSockets when entering bfcache; without this,
    // returning via Back shows "You were disconnected" even though we can
    // simply reconnect and replay missed events.
    window.addEventListener('pagehide', function () {
        suspendForPageHide();
    });
    window.addEventListener('pageshow', function (event) {
        if (event.persisted) {
            resumeFromPageShow();
        }
    });

    // Reconnect immediately when the browser comes back online.
    window.addEventListener('online', function () {
        if (!pageInactive && !receiver.websocket) {
            receiver.reconnectAttempts = 0;
            connectWs();
        }
    });

    connectWs();
}
