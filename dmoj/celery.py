import logging
import os
import socket

from celery import Celery
from celery.signals import task_failure

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'dmoj.settings')

app = Celery('dmoj')

from django.conf import settings  # noqa: E402

# Load every CELERY_* Django setting as its modern lowercase Celery key
# (e.g. CELERY_BROKER_URL -> broker_url).  Passing the module path (rather
# than the settings object) is the form Celery expects for Django, and it also
# lets Celery's worker skip the spurious "old-style setting" warnings.
app.config_from_object('django.conf:settings', namespace='CELERY')

# Backwards-compatible secret overrides.  These intentionally win over the
# plain settings so deployments can keep credentials out of local_settings.py.
broker_url = getattr(settings, 'CELERY_BROKER_URL_SECRET', None)
if broker_url:
    app.conf.broker_url = broker_url

result_backend = getattr(settings, 'CELERY_RESULT_BACKEND_SECRET', None)
if not result_backend:
    result_backend = getattr(settings, 'CELERY_RESULT_BACKEND', None)
if not result_backend:
    # Fall back to the broker (previous behaviour) when no dedicated result
    # backend is configured.  Unlike the old code this does not mutate
    # broker_url, so ``celery inspect`` and retries keep using the broker.
    result_backend = app.conf.broker_url
app.conf.result_backend = result_backend

app.autodiscover_tasks()

logger = logging.getLogger('judge.celery')


@task_failure.connect()
def celery_failure_log(sender=None, task_id=None, exception=None, traceback=None, **kwargs):
    logger.error('Celery Task %s: %s on %s', getattr(sender, 'name', sender), task_id,
                 socket.gethostname(), exc_info=(type(exception), exception, traceback))
