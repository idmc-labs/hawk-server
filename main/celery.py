import os
from logging.config import dictConfig

from banjo_utils.celery_health.worker import setup_worker_heartbeat
from celery import Celery
from celery.signals import setup_logging

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "main.settings")

app = Celery("main")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

# Worker bootstep: touches $BANJO_CELERY_HEARTBEAT_FILE (default /tmp/celery_worker_heartbeat) every 30s;
# banjo-celery-probe reads it.
setup_worker_heartbeat(app)


@setup_logging.connect
def setup_django_logging(**_: object) -> None:
    """Configure worker and beat logging from Django's LOGGING instead of Celery's handlers."""
    from django.conf import settings

    dictConfig(settings.LOGGING)
