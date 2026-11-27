import json
import logging
import socket
import threading

from django.conf import settings
from websocket import WebSocketException, create_connection

__all__ = ['EventPostingError', 'EventPoster', 'post', 'last']

logger = logging.getLogger('judge.event')

_local = threading.local()


class EventPostingError(RuntimeError):
    pass


class EventPoster(object):
    """Small synchronous producer client for the realtime event daemon.

    One connection is reused per thread.  Every call is bounded by
    ``EVENT_DAEMON_POST_TIMEOUT`` so a hung/restarting daemon can never block
    the bridge (or a web worker) indefinitely.
    """

    def __init__(self):
        self._conn = None
        self._timeout = getattr(settings, 'EVENT_DAEMON_POST_TIMEOUT', 5)
        self._connect()

    def close(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _connect(self):
        self._conn = create_connection(settings.EVENT_DAEMON_POST, timeout=self._timeout)
        key = getattr(settings, 'EVENT_DAEMON_KEY', None)
        if key is not None:
            response = self._request({'command': 'auth', 'key': key})
            if response.get('status') == 'error':
                raise EventPostingError(response.get('code', 'auth-failed'))

    def _request(self, payload):
        if self._conn is None:
            self._connect()
        self._conn.send(json.dumps(payload))
        response = json.loads(self._conn.recv())
        if not isinstance(response, dict):
            raise EventPostingError('malformed response')
        if response.get('status') == 'error':
            raise EventPostingError(response.get('code', 'unknown-error'))
        return response

    def post(self, channel, message):
        return self._request({
            'command': 'post',
            'channel': channel,
            'message': message,
        })['id']

    def last(self):
        return self._request({'command': 'last-msg'})['id']


def _get_poster():
    poster = getattr(_local, 'poster', None)
    if poster is None:
        poster = _local.poster = EventPoster()
    return poster


def _reset_poster():
    poster = getattr(_local, 'poster', None)
    if poster is not None:
        poster.close()
        del _local.poster


def _call(method, *args):
    retries = max(0, getattr(settings, 'EVENT_DAEMON_POST_RETRIES', 2))
    for attempt in range(retries + 1):
        try:
            return getattr(_get_poster(), method)(*args)
        except EventPostingError as exc:
            # A protocol/auth error will not fix itself by retrying.
            logger.error('Event daemon rejected request (%s): %s', method, exc)
            _reset_poster()
            return 0
        except (WebSocketException, socket.error, OSError, ValueError) as exc:
            _reset_poster()
            if attempt >= retries:
                logger.warning('Could not post realtime event (%s) after %d attempts: %s',
                               method, attempt + 1, exc)
                return 0
    return 0


def post(channel, message):
    return _call('post', channel, message)


def last():
    return _call('last')
