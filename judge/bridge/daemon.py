import ctypes
import gc
import logging
import signal
import threading
from functools import partial

from django import db
from django.conf import settings

from judge.bridge.django_handler import DjangoHandler
from judge.bridge.judge_handler import JudgeHandler
from judge.bridge.judge_list import JudgeList
from judge.bridge.server import Server
from judge.models import Judge, Submission

logger = logging.getLogger('judge.bridge')


def reset_judges():
    Judge.objects.update(online=False, ping=None, load=None)


def _start_memory_maintenance(stop):
    """Periodically collect cycles and return free arenas to the OS.

    The bridge used to call gc.collect() after every submission, which is
    expensive; doing it out-of-band keeps RSS flat without adding latency to
    grading.  malloc_trim is a no-op on non-glibc platforms.
    """
    try:
        libc = ctypes.CDLL('libc.so.6')
    except OSError:
        libc = None

    while not stop.wait(300):
        gc.collect()
        if libc is not None:
            try:
                libc.malloc_trim(0)
            except Exception:
                pass


def judge_daemon():
    # Move startup objects (Django app registry, settings, ...) into the
    # permanent generation so the collector does not rescan them every cycle.
    gc.collect()
    gc.freeze()

    reset_judges()
    Submission.objects.filter(status__in=Submission.IN_PROGRESS_GRADING_STATUS) \
        .update(status='IE', result='IE', error=None)
    judges = JudgeList()

    judge_server = Server(settings.BRIDGED_JUDGE_ADDRESS, partial(JudgeHandler, judges=judges))
    django_server = Server(settings.BRIDGED_DJANGO_ADDRESS, partial(DjangoHandler, judges=judges))

    threading.Thread(target=django_server.serve_forever, daemon=True).start()
    threading.Thread(target=judge_server.serve_forever, daemon=True).start()

    stop = threading.Event()
    threading.Thread(target=_start_memory_maintenance, args=(stop,), daemon=True).start()

    def signal_handler(signum, _):
        logger.info('Exiting due to %s', signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGQUIT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        stop.wait()
    finally:
        django_server.shutdown()
        judge_server.shutdown()
        db.connections.close_all()
