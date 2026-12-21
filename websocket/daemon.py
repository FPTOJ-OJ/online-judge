#!/usr/bin/env python3
"""DMOJ realtime event fan-out daemon (pure Python / aiohttp).

Topology:
  - port WS_GET_PORT   (15100): browsers subscribe to channels (public).
  - port WS_POST_PORT  (15101): application workers publish events.
  - port WS_HTTP_PORT  (15102): long-polling fallback /channels/<ch>|<ch>?last=<id>
                                and optional /health endpoint.
"""

from __future__ import annotations

import asyncio
import bisect
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hmac
import itertools
import json
import os
import signal
import sys
import time
from typing import Any, Callable

from aiohttp import WSMsgType, web


def env_int(name: str, fallback: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return fallback
    try:
        return int(raw, 10)
    except ValueError:
        return fallback


def env_bool(name: str, fallback: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return fallback
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    get_host: str
    get_port: int
    post_host: str
    post_port: int
    http_host: str
    http_port: int
    long_poll_timeout: int
    max_queue: int
    max_catch_up_messages: int
    max_payload: int
    heartbeat_interval: int
    max_clients: int
    max_buffered_bytes: int
    key: str | None
    health_endpoint: bool

    @classmethod
    def from_env(cls) -> "Config":
        default_host = os.environ.get("WS_BIND_HOST") or "127.0.0.1"
        raw_key = os.environ.get("EVENT_DAEMON_KEY")
        return cls(
            get_host=os.environ.get("WS_GET_HOST") or default_host,
            get_port=env_int("WS_GET_PORT", 15100),
            post_host=os.environ.get("WS_POST_HOST") or default_host,
            post_port=env_int("WS_POST_PORT", 15101),
            http_host=os.environ.get("WS_HTTP_HOST") or default_host,
            http_port=env_int("WS_HTTP_PORT", 15102),
            long_poll_timeout=env_int("WS_LONG_POLL_TIMEOUT", 29000),
            max_queue=env_int("WS_MAX_QUEUE", 5000),
            max_catch_up_messages=env_int("WS_MAX_CATCH_UP_MESSAGES", 2000),
            max_payload=env_int("WS_MAX_PAYLOAD", 1024 * 1024),
            heartbeat_interval=env_int("WS_HEARTBEAT_INTERVAL", 30000),
            max_clients=env_int("WS_MAX_CLIENTS", 20000),
            max_buffered_bytes=env_int("WS_MAX_BUFFERED_BYTES", 2 * 1024 * 1024),
            key=raw_key if raw_key else None,
            health_endpoint=env_bool("WS_HEALTH_ENDPOINT", True),
        )


def _ts() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def log(*args: Any) -> None:
    print(_ts(), "[ws]", *args, flush=True)


def log_error(*args: Any) -> None:
    print(_ts(), "[ws]", *args, file=sys.stderr, flush=True)


@dataclass(slots=True)
class MessageEntry:
    id: int
    channel: str
    message: Any
    payload_json: str


class MessageStore:
    """Bounded ring buffer of recent messages indexed by strictly increasing id."""

    def __init__(self, capacity: int, start_id: int) -> None:
        self.capacity = max(1, int(capacity))
        self.buffer: deque[MessageEntry] = deque(maxlen=self.capacity)
        # IDs are wall-clock based so that they keep increasing across restarts.
        self.last_id = start_id

    def __len__(self) -> int:
        return len(self.buffer)

    def add(self, channel: str, message: Any) -> MessageEntry:
        self.last_id += 1
        entry_id = self.last_id
        payload_json = json.dumps(
            {"id": entry_id, "channel": channel, "message": message},
            separators=(",", ":"),
        )
        entry = MessageEntry(
            id=entry_id,
            channel=channel,
            message=message,
            payload_json=payload_json,
        )
        self.buffer.append(entry)
        return entry

    def for_each_after(
        self, last_id: int, callback: Callable[[MessageEntry], bool | None]
    ) -> None:
        if not self.buffer:
            return
        idx = bisect.bisect_right(self.buffer, last_id, key=lambda e: e.id)
        for entry in itertools.islice(self.buffer, idx, None):
            if callback(entry) is False:
                return


class ReceiverClient:
    __slots__ = ("ws", "request", "channels", "last_msg")

    def __init__(self, ws: web.WebSocketResponse, request: web.Request) -> None:
        self.ws = ws
        self.request = request
        self.channels: set[str] = set()
        self.last_msg: int = 0


class Poller:
    __slots__ = ("channels", "future", "done")

    def __init__(self, channels: set[str], loop: asyncio.AbstractEventLoop) -> None:
        self.channels = channels
        self.future: asyncio.Future[MessageEntry] = loop.create_future()
        self.done = False


def normalise_command(request: Any) -> str | None:
    if not isinstance(request, dict):
        return None
    cmd = request.get("command")
    if not isinstance(cmd, str):
        return None
    return cmd.replace("-", "_")


def valid_channel_list(value: Any) -> bool:
    return (
        isinstance(value, list)
        and 0 < len(value) <= 1000
        and all(isinstance(ch, str) and 0 < len(ch) <= 256 for ch in value)
    )


class EventDaemon:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.start_time = time.time()
        self.store = MessageStore(config.max_queue, int(time.time() * 1000))

        self.receiver_clients: set[ReceiverClient] = set()
        self.sender_sockets: set[web.WebSocketResponse] = set()
        self.followers: set[ReceiverClient] = set()
        self.channel_followers: dict[str, set[ReceiverClient]] = {}
        self.waiters: dict[str, set[Poller]] = {}

        self.counters: dict[str, int] = {
            "connections": 0,
            "disconnections": 0,
            "posted": 0,
            "delivered": 0,
            "dropped_slow": 0,
        }

    def add_to_channel_index(self, client: ReceiverClient) -> None:
        for channel in client.channels:
            bucket = self.channel_followers.get(channel)
            if bucket is None:
                bucket = set()
                self.channel_followers[channel] = bucket
            bucket.add(client)

    def remove_from_channel_index(self, client: ReceiverClient) -> None:
        for channel in client.channels:
            bucket = self.channel_followers.get(channel)
            if bucket is not None:
                bucket.discard(client)
                if not bucket:
                    del self.channel_followers[channel]

    def remove_poller(self, poller: Poller) -> None:
        if poller.done:
            return
        poller.done = True
        for channel in poller.channels:
            bucket = self.waiters.get(channel)
            if bucket is not None:
                bucket.discard(poller)
                if not bucket:
                    del self.waiters[channel]

    async def send_json(self, ws: web.WebSocketResponse, payload: dict[str, Any]) -> None:
        if ws.closed:
            return
        try:
            await ws.send_str(json.dumps(payload, separators=(",", ":")))
        except Exception as exc:
            log_error("send_json failed:", exc)

    async def send_entry(self, client: ReceiverClient, entry: MessageEntry) -> bool:
        ws = client.ws
        if ws.closed:
            return False
        transport = client.request.transport
        if transport is not None:
            buffered = transport.get_write_buffer_size()
            if buffered > self.config.max_buffered_bytes:
                self.counters["dropped_slow"] += 1
                log(
                    "dropping slow consumer",
                    client.request.remote,
                    f"buffered={buffered}",
                )
                try:
                    transport.close()
                except Exception:
                    pass
                return False
        try:
            await ws.send_str(entry.payload_json)
            client.last_msg = entry.id
            self.counters["delivered"] += 1
            return True
        except Exception as exc:
            log_error("send failed:", exc)
            try:
                await ws.close()
            except Exception:
                pass
            return False

    async def catch_up(self, client: ReceiverClient, limit: int) -> None:
        matched: list[MessageEntry] = []

        def collect(entry: MessageEntry) -> bool:
            if entry.channel in client.channels:
                matched.append(entry)
                if len(matched) >= limit:
                    return False
            return True

        self.store.for_each_after(client.last_msg, collect)
        for entry in matched:
            if not await self.send_entry(client, entry):
                break

    async def broadcast(self, entry: MessageEntry) -> None:
        subscribers = self.channel_followers.get(entry.channel)
        if subscribers:
            for client in list(subscribers):
                await self.send_entry(client, entry)

        pending = self.waiters.get(entry.channel)
        if pending:
            for poller in list(pending):
                self.remove_poller(poller)
                if not poller.future.done():
                    poller.future.set_result(entry)

    async def publish(self, channel: str, message: Any) -> int:
        entry = self.store.add(channel, message)
        self.counters["posted"] += 1
        await self.broadcast(entry)
        return entry.id

    # -----------------------------------------------------------------------
    # Public subscription server (port 15100)
    # -----------------------------------------------------------------------

    async def handle_ws_get(self, request: web.Request) -> web.StreamResponse:
        heartbeat = (
            self.config.heartbeat_interval / 1000.0
            if self.config.heartbeat_interval > 0
            else None
        )
        ws = web.WebSocketResponse(
            heartbeat=heartbeat,
            max_msg_size=self.config.max_payload,
            autoping=True,
            compress=False,
        )
        await ws.prepare(request)

        if len(self.receiver_clients) >= self.config.max_clients:
            log("refusing connection: max_clients reached")
            await ws.close(code=1013, message=b"server busy")
            return ws

        transport = request.transport
        if transport is not None:
            high = max(65536, self.config.max_buffered_bytes)
            transport.set_write_buffer_limits(high=high, low=high // 4)

        client = ReceiverClient(ws, request)
        self.receiver_clients.add(client)
        self.counters["connections"] += 1

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        req_data = json.loads(msg.data)
                    except json.JSONDecodeError as err:
                        await self.send_json(
                            ws,
                            {
                                "status": "error",
                                "code": "syntax-error",
                                "message": str(err),
                            },
                        )
                        continue

                    command = normalise_command(req_data)
                    if command == "start_msg":
                        start = req_data.get("start")
                        if (
                            isinstance(start, int)
                            and not isinstance(start, bool)
                            and start >= 0
                        ):
                            client.last_msg = start
                        else:
                            await self.send_json(
                                ws,
                                {
                                    "status": "error",
                                    "code": "invalid-start",
                                    "message": "invalid start message id",
                                },
                            )
                    elif command == "set_filter":
                        filt = req_data.get("filter")
                        if not valid_channel_list(filt):
                            await self.send_json(
                                ws,
                                {
                                    "status": "error",
                                    "code": "invalid-filter",
                                    "message": "invalid filter: " + json.dumps(filt),
                                },
                            )
                            continue
                        self.remove_from_channel_index(client)
                        client.channels = set(filt)
                        self.add_to_channel_index(client)
                        self.followers.add(client)
                        await self.catch_up(client, self.config.max_catch_up_messages)
                    else:
                        await self.send_json(
                            ws,
                            {
                                "status": "error",
                                "code": "bad-command",
                                "message": f"bad command: {command}",
                            },
                        )
                elif msg.type == WSMsgType.ERROR:
                    log_error("receiver socket error:", ws.exception())
        finally:
            self.counters["disconnections"] += 1
            self.followers.discard(client)
            self.remove_from_channel_index(client)
            client.channels.clear()
            self.receiver_clients.discard(client)

        return ws

    # -----------------------------------------------------------------------
    # Producer server (port 15101)
    # -----------------------------------------------------------------------

    def _keys_match(self, candidate: Any) -> bool:
        if not isinstance(candidate, str) or self.config.key is None:
            return False
        return hmac.compare_digest(
            candidate.encode("utf-8"), self.config.key.encode("utf-8")
        )

    async def handle_ws_post(self, request: web.Request) -> web.StreamResponse:
        # Producer clients (Django workers) use a synchronous request/response
        # protocol and do not read unsolicited frames while idle. Sending
        # WebSocket heartbeats here causes a PONG timeout every 30 seconds and
        # forces reconnects; request timeouts on the client side are enough.
        ws = web.WebSocketResponse(
            heartbeat=None,
            max_msg_size=self.config.max_payload,
            autoping=True,
            compress=False,
        )
        await ws.prepare(request)
        self.sender_sockets.add(ws)

        authenticated = not bool(self.config.key)

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        req_data = json.loads(msg.data)
                    except json.JSONDecodeError as err:
                        await self.send_json(
                            ws,
                            {
                                "status": "error",
                                "code": "syntax-error",
                                "message": str(err),
                            },
                        )
                        continue

                    command = normalise_command(req_data)
                    if command == "auth":
                        if not self.config.key:
                            await self.send_json(ws, {"status": "success"})
                        elif self._keys_match(req_data.get("key")):
                            authenticated = True
                            await self.send_json(ws, {"status": "success"})
                        else:
                            await self.send_json(
                                ws, {"status": "error", "code": "invalid-key"}
                            )
                    elif command == "post":
                        if not authenticated:
                            await self.send_json(
                                ws, {"status": "error", "code": "unauthorized"}
                            )
                            continue
                        channel = req_data.get("channel")
                        if not isinstance(channel, str) or not (0 < len(channel) <= 256):
                            await self.send_json(
                                ws, {"status": "error", "code": "invalid-channel"}
                            )
                            continue
                        entry_id = await self.publish(channel, req_data.get("message"))
                        await self.send_json(ws, {"status": "success", "id": entry_id})
                    elif command == "last_msg":
                        await self.send_json(
                            ws, {"status": "success", "id": self.store.last_id}
                        )
                    else:
                        await self.send_json(
                            ws,
                            {
                                "status": "error",
                                "code": "bad-command",
                                "message": f"bad command: {command}",
                            },
                        )
                elif msg.type == WSMsgType.ERROR:
                    log_error("sender socket error:", ws.exception())
        finally:
            self.sender_sockets.discard(ws)

        return ws

    # -----------------------------------------------------------------------
    # HTTP Long-polling & Health server (port 15102)
    # -----------------------------------------------------------------------

    async def handle_http(self, request: web.Request) -> web.Response:
        pathname = request.path

        if self.config.health_endpoint and pathname == "/health":
            payload = {
                "status": "ok",
                "uptime": round(time.time() - self.start_time),
                "clients": len(self.receiver_clients),
                "followers": len(self.followers),
                "pollers": len(self.waiters),
                "queued": len(self.store),
                "last_id": self.store.last_id,
                "counters": self.counters,
            }
            return web.Response(
                status=200,
                text=json.dumps(payload, separators=(",", ":")),
                content_type="application/json",
                headers={"Cache-Control": "no-store"},
            )

        if not pathname.startswith("/channels/"):
            return web.Response(
                status=404, text="404 Not Found", content_type="text/plain"
            )

        channel_list = pathname[len("/channels/") :].split("|")
        if len(channel_list) == 1 and not channel_list[0]:
            return web.Response(
                status=400, text="400 Bad Request", content_type="text/plain"
            )
        if len(channel_list) > 100 or any(
            not ch or len(ch) > 256 for ch in channel_list
        ):
            return web.Response(
                status=400, text="400 Bad Request", content_type="text/plain"
            )

        raw_last = request.query.get("last", "0")
        try:
            last_msg = int(raw_last, 10)
            if last_msg < 0:
                last_msg = 0
        except ValueError:
            last_msg = 0

        channels_set = set(channel_list)
        replay: MessageEntry | None = None

        def find_first(entry: MessageEntry) -> bool:
            nonlocal replay
            if entry.channel in channels_set:
                replay = entry
                return False
            return True

        self.store.for_each_after(last_msg, find_first)
        if replay is not None:
            self.counters["delivered"] += 1
            return web.Response(
                status=200,
                text=replay.payload_json,
                content_type="application/json",
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )

        loop = asyncio.get_running_loop()
        poller = Poller(channels_set, loop)
        for ch in channels_set:
            bucket = self.waiters.get(ch)
            if bucket is None:
                bucket = set()
                self.waiters[ch] = bucket
            bucket.add(poller)

        try:
            entry = await asyncio.wait_for(
                poller.future, timeout=self.config.long_poll_timeout / 1000.0
            )
            self.counters["delivered"] += 1
            return web.Response(
                status=200,
                text=entry.payload_json,
                content_type="application/json",
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        except asyncio.TimeoutError:
            return web.Response(
                status=504,
                text='{"error": "timeout"}',
                content_type="application/json",
            )
        finally:
            self.remove_poller(poller)


async def run_daemon(config: Config) -> None:
    daemon = EventDaemon(config)

    app_get = web.Application()
    app_get.router.add_get("/{tail:.*}", daemon.handle_ws_get)

    app_post = web.Application()
    app_post.router.add_get("/{tail:.*}", daemon.handle_ws_post)

    app_http = web.Application()
    app_http.router.add_get("/{tail:.*}", daemon.handle_http)

    runners: list[web.AppRunner] = []
    for app, host, port in (
        (app_get, config.get_host, config.get_port),
        (app_post, config.post_host, config.post_port),
        (app_http, config.http_host, config.http_port),
    ):
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        runners.append(runner)
        site = web.TCPSite(
            runner,
            host,
            port,
            backlog=2048,
            shutdown_timeout=3.0,
        )
        await site.start()

    log(
        "realtime daemon started",
        json.dumps(
            {
                "get": f"{config.get_host}:{config.get_port}",
                "post": f"{config.post_host}:{config.post_port}",
                "http": f"{config.http_host}:{config.http_port}",
                "max_queue": config.max_queue,
                "max_clients": config.max_clients,
                "auth": bool(config.key),
            }
        ),
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _on_signal(sig_name: str) -> None:
        if not stop_event.is_set():
            log("received", sig_name, "- shutting down")
            stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, _on_signal, sig.name)

    await stop_event.wait()

    # Cancel pending long-pollers
    pending: set[Poller] = set()
    for bucket in daemon.waiters.values():
        pending.update(bucket)
    for poller in pending:
        daemon.remove_poller(poller)
        if not poller.future.done():
            poller.future.cancel()
    daemon.waiters.clear()

    # Close active WebSockets
    close_tasks = []
    for client in list(daemon.receiver_clients):
        close_tasks.append(client.ws.close(code=1001, message=b"server shutting down"))
    for ws in list(daemon.sender_sockets):
        close_tasks.append(ws.close(code=1001, message=b"server shutting down"))
    if close_tasks:
        await asyncio.gather(*close_tasks, return_exceptions=True)

    await asyncio.gather(*(r.cleanup() for r in runners), return_exceptions=True)


def main() -> None:
    config = Config.from_env()
    try:
        asyncio.run(run_daemon(config))
    except Exception as exc:
        log_error("fatal error:", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
