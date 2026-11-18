from django.conf import settings

from main.celery import app
from main.testing import TestCase


class CeleryConfigTest(TestCase):
    def test_tests_run_tasks_eagerly(self) -> None:
        assert app.conf.task_always_eager is True

    def test_beat_schedule_tasks_are_registered(self) -> None:
        app.loader.import_default_modules()
        for name, entry in settings.CELERY_BEAT_SCHEDULE.items():
            assert entry["task"] in app.tasks, name
