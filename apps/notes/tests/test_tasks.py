from celery.result import EagerResult

from apps.notes.models import Note
from apps.notes.tasks import count_notes
from apps.users.models import User
from main.testing import TestCase


class CountNotesTaskTest(TestCase):
    def test_delay_runs_eagerly(self) -> None:
        user = User.objects.create_user(email="user@example.com", password="pass-123-word")
        Note.objects.create(title="One", owner=user)
        Note.objects.create(title="Two", owner=user)

        result = count_notes.delay()

        assert isinstance(result, EagerResult)
        assert result.get() == 2
