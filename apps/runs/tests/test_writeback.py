import datetime as dt
import pickle
import typing
from unittest import mock

import pytest
from celery.exceptions import Retry
from django.test import override_settings
from sentry_sdk.integrations.celery import beat as sentry_celery_beat

from apps.api_clients.models import ApiClient
from apps.helix import fake
from apps.helix.writer import HelixBusyError, HelixWriteError
from apps.jobs.base import JobQueue
from apps.jobs.fill_event_narrative import FILL_EVENT_NARRATIVE
from apps.jobs.fill_pcode import FILL_PCODE
from apps.jobs.fill_public_figure_analysis import FILL_PUBLIC_FIGURE_ANALYSIS
from apps.runs import locks, tasks, writeback
from apps.runs.models import Run, RunEntity
from apps.runs.push import PushedEntity, push_entities
from main.celery import app as celery_app
from main.cronjobs import SCHEDULES, CeleryQueue
from main.testing import TestCase, capture_sentry

if typing.TYPE_CHECKING:
    from apps.jobs.registry import AnyJob

NOW = dt.datetime(2026, 12, 4, 10, 0, tzinfo=dt.UTC)
OUTPUTS: dict[str, dict[str, typing.Any]] = {
    FILL_PCODE.name: {"pcode": "NPL01", "pcode_source": "test", "pcode_accuracy": "ADM1"},
    FILL_EVENT_NARRATIVE.name: {"event_narrative_hawk": "Floods"},
    FILL_PUBLIC_FIGURE_ANALYSIS.name: {"public_figure_analysis_hawk": "Analysis"},
}


class WritebackTestCase(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.api_client = ApiClient.create(name="helix", token="token")

    @typing.override
    def setUp(self) -> None:
        fake.reset()
        self.addCleanup(fake.reset)

    def ready(
        self,
        job: AnyJob,
        *entity_ids: int,
        queue: JobQueue = JobQueue.BACKGROUND,
        ready_at: dt.datetime = NOW - dt.timedelta(minutes=1),
    ) -> Run:
        """Push `entity_ids` and make them ready with the job's output, as a drain does."""
        entities = [
            PushedEntity(id=entity_id, preconditions={"hawk_hash": f"h{entity_id}"}, input={}) for entity_id in entity_ids
        ]
        with mock.patch("apps.runs.queue.nudge_drain"):
            run = push_entities(job, self.api_client, queue, entities)
        RunEntity.objects.filter(run=run).update(
            status=RunEntity.Status.READY,
            output=OUTPUTS[job.name],
            job_version=3,
            ready_at=ready_at,
        )
        return run

    def rows(self, *fields: str) -> list[tuple[typing.Any, ...]]:
        return list(RunEntity.objects.order_by("job", "entity_id").values_list("job", "entity_id", *fields))

    def flush(self) -> None:
        with mock.patch("django.utils.timezone.now", return_value=NOW):
            writeback.flush_background()


class BackgroundFlushTest(WritebackTestCase):
    def test_ready_background_rows_are_written_per_job_and_become_sent(self) -> None:
        self.ready(FILL_PCODE, 1, 2)
        self.ready(FILL_EVENT_NARRATIVE, 3, ready_at=NOW - dt.timedelta(minutes=5))

        self.flush()

        event_write, pcode_write = fake.calls()
        assert (event_write.trigger_action, event_write.name) == (
            "fill_event_narrative",
            "hawk:fill_event_narrative:flush:2026-12-04T10:00:00Z",
        )
        assert event_write.entities == [
            {
                "id": 3,
                "fields": {"event_narrative_hawk": "Floods", "hawk_processing_needed": False, "hawk_version": 3},
                "preconditions": {"hawk_hash": "h3"},
            },
        ]
        assert (pcode_write.trigger_action, pcode_write.name) == ("fill_pcode", "hawk:fill_pcode:flush:2026-12-04T10:00:00Z")
        assert [entity["id"] for entity in pcode_write.entities] == [1, 2]
        assert pcode_write.entities[0]["fields"] == {
            "pcode": "NPL01",
            "pcode_source": "test",
            "pcode_accuracy": "ADM1",
            "hawk_processing_needed": False,
            "hawk_version": 3,
        }
        assert self.rows("status", "bulk_import_id", "sent_at") == [
            ("fill_event_narrative", 3, "sent", event_write.bulk_import_id, NOW),
            ("fill_pcode", 1, "sent", pcode_write.bulk_import_id, NOW),
            ("fill_pcode", 2, "sent", pcode_write.bulk_import_id, NOW),
        ]
        assert writeback.last_flush() == {"at": NOW, "outcome": "ok", "written": 3}

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=2)
    def test_rows_are_written_in_chunks_oldest_first(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3)
        self.ready(FILL_PCODE, 4, 5, ready_at=NOW - dt.timedelta(hours=1))

        self.flush()

        assert [[entity["id"] for entity in call.entities] for call in fake.calls()] == [[4, 5], [1, 2], [3]]
        assert {status for _, _, status in self.rows("status")} == {"sent"}

    def test_priority_and_unfinished_rows_are_left_alone(self) -> None:
        self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        with mock.patch("apps.runs.queue.nudge_drain"):
            push_entities(FILL_PCODE, self.api_client, JobQueue.BACKGROUND, [PushedEntity(id=2, preconditions={}, input={})])

        with mock.patch("apps.runs.writeback.on_priority_ready"):
            self.flush()

        assert fake.calls() == []
        assert self.rows("status") == [("fill_pcode", 2, "queued"), ("fill_public_figure_analysis", 1, "ready")]
        assert writeback.last_flush() == {"at": NOW, "outcome": "nothing to write", "written": 0}

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=1)
    def test_helix_busy_stops_the_tick_and_rows_stay_ready(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3)

        with (
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[41, HelixBusyError("import 40 in progress")]),
            self.assertLogs("apps.runs.writeback", "WARNING"),
        ):
            self.flush()

        assert self.rows("status", "bulk_import_id") == [
            ("fill_pcode", 1, "sent", 41),
            ("fill_pcode", 2, "ready", None),
            ("fill_pcode", 3, "ready", None),
        ]
        assert writeback.last_flush() == {"at": NOW, "outcome": "helix busy: import 40 in progress", "written": 1}

    def test_a_write_error_stops_the_tick_and_rows_stay_ready(self) -> None:
        self.ready(FILL_PCODE, 1)
        self.ready(FILL_EVENT_NARRATIVE, 2)
        fake.raise_next(HelixWriteError("HTTP 502"))

        with self.assertLogs("apps.runs.writeback", "ERROR"):
            self.flush()

        assert fake.calls() == []
        assert {status for _, _, status in self.rows("status")} == {"ready"}
        assert writeback.last_flush() == {"at": NOW, "outcome": "error: HTTP 502", "written": 0}

    def test_the_tick_is_skipped_while_another_write_holds_the_lock(self) -> None:
        self.ready(FILL_PCODE, 1)

        with locks.AdvisoryLockConnection() as holder:
            assert holder.try_lock(locks.WRITEBACK_LOCK_KEY)
            self.flush()

        assert fake.calls() == []
        assert self.rows("status") == [("fill_pcode", 1, "ready")]
        assert writeback.last_flush() == {"at": NOW, "outcome": "skipped: another write-back holds the lock", "written": 0}

    def test_rows_ready_too_long_fail_with_one_sentry_event(self) -> None:
        self.ready(FILL_PCODE, 1, 2, ready_at=NOW - dt.timedelta(hours=25))
        self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 3, queue=JobQueue.PRIORITY, ready_at=NOW - dt.timedelta(hours=25))
        self.ready(FILL_PCODE, 4, ready_at=NOW - dt.timedelta(hours=23))

        with capture_sentry() as envelopes, self.assertLogs("apps.runs.writeback", "ERROR"):
            self.flush()

        assert self.rows("status", "failure_reason") == [
            ("fill_pcode", 1, "failed", "Not written back to Helix within 24 hours"),
            ("fill_pcode", 2, "failed", "Not written back to Helix within 24 hours"),
            ("fill_pcode", 4, "sent", ""),
            ("fill_public_figure_analysis", 3, "failed", "Not written back to Helix within 24 hours"),
        ]
        events = [item.payload.json or {} for envelope in envelopes for item in envelope.items if item.type == "event"]
        assert len(events) == 1
        assert events[0]["logentry"]["formatted"] == "3 entities were ready for more than 24 hours and failed"

    def test_flush_task_runs_on_the_default_queue_at_the_configured_interval(self) -> None:
        entry = SCHEDULES["flush-writebacks"]
        assert (entry.task, entry.queue) == ("apps.runs.tasks.flush_writebacks", CeleryQueue.default)
        assert entry.schedule.run_every == dt.timedelta(minutes=5)  # pyright: ignore[reportAttributeAccessIssue]
        with override_settings(HAWK_WRITEBACK_INTERVAL_MINUTES=7):
            assert entry.schedule.run_every == dt.timedelta(minutes=7)  # pyright: ignore[reportAttributeAccessIssue]
            # Beat's persistent scheduler pickles schedules; Sentry Crons reads the interval.
            assert pickle.loads(pickle.dumps(entry.schedule)).run_every == dt.timedelta(minutes=7)  # noqa: S301
            monitor_config = sentry_celery_beat._get_monitor_config(entry.schedule, celery_app, "flush-writebacks")  # pyright: ignore[reportPrivateUsage]
            assert monitor_config.get("schedule") == {
                "type": "interval",
                "value": 7,
                "unit": "minute",
            }

        self.ready(FILL_PCODE, 1)
        with mock.patch("django.utils.timezone.now", return_value=NOW):
            tasks.flush_writebacks()
        assert len(fake.calls()) == 1


class PriorityWriteTest(WritebackTestCase):
    def priority_ids(self, run: Run) -> list[int]:
        return list(RunEntity.objects.filter(run=run).order_by("entity_id").values_list("pk", flat=True))

    def test_ready_priority_rows_are_written_at_once_per_job(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)

        with mock.patch("django.utils.timezone.now", return_value=NOW):
            writeback.on_priority_ready(self.priority_ids(run))

        [call] = fake.calls()
        assert call.trigger_action == "fill_public_figure_analysis"
        assert call.name == f"hawk:fill_public_figure_analysis:{run.public_id}:2026-12-04T10:00:00Z"
        assert [entity["id"] for entity in call.entities] == [1, 2]
        assert self.rows("status", "bulk_import_id") == [
            ("fill_public_figure_analysis", 1, "sent", call.bulk_import_id),
            ("fill_public_figure_analysis", 2, "sent", call.bulk_import_id),
        ]

    def test_rows_of_several_runs_go_in_one_write_per_job(self) -> None:
        first = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        second = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 2, queue=JobQueue.PRIORITY)

        with mock.patch("django.utils.timezone.now", return_value=NOW):
            writeback.write_priority([*self.priority_ids(first), *self.priority_ids(second)])

        [call] = fake.calls()
        assert call.name == "hawk:fill_public_figure_analysis:priority:2026-12-04T10:00:00Z"

    def test_rows_no_longer_ready_are_skipped(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)
        RunEntity.objects.filter(entity_id=1).update(status=RunEntity.Status.SENT)

        writeback.write_priority(self.priority_ids(run))

        [call] = fake.calls()
        assert [entity["id"] for entity in call.entities] == [2]

    def test_on_priority_ready_enqueues_the_write_on_the_default_queue(self) -> None:
        with mock.patch.object(tasks.write_priority, "delay") as delay:
            writeback.on_priority_ready([4, 5])
        delay.assert_called_once_with([4, 5])
        assert celery_app.amqp.router.route({}, tasks.write_priority.name)["queue"].name == CeleryQueue.default.name

    def test_a_write_that_cannot_be_enqueued_is_logged(self) -> None:
        with (
            mock.patch.object(tasks.write_priority, "delay", side_effect=ConnectionError("broker down")),
            self.assertLogs("apps.runs.writeback", "ERROR"),
        ):
            writeback.on_priority_ready([4])

    def test_a_busy_helix_retries_with_exponential_backoff(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)

        for retries, countdown in ((0, 30), (1, 60), (3, 240)):
            fake.raise_next(HelixBusyError("busy"))
            with (
                mock.patch.object(tasks.write_priority, "retry", side_effect=Retry()) as retry,
                pytest.raises(Retry),
            ):
                tasks.write_priority.apply(args=(self.priority_ids(run),), retries=retries)
            assert retry.call_args.kwargs["countdown"] == countdown

        assert self.rows("status") == [("fill_public_figure_analysis", 1, "ready")]

    def test_the_held_write_lock_is_retried(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)

        with (
            locks.AdvisoryLockConnection() as holder,
            mock.patch.object(tasks.write_priority, "retry", side_effect=Retry()) as retry,
        ):
            holder.try_lock(locks.WRITEBACK_LOCK_KEY)
            with pytest.raises(Retry):
                tasks.write_priority.apply(args=(self.priority_ids(run),))

        retry.assert_called_once()
        assert fake.calls() == []

    def test_rows_fail_after_the_last_attempt(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)
        fake.raise_next(HelixWriteError("HTTP 502"))

        with (
            mock.patch.object(tasks.write_priority, "retry") as retry,
            self.assertLogs("apps.runs.tasks", "ERROR"),
        ):
            tasks.write_priority.apply(args=(self.priority_ids(run),), retries=4)

        retry.assert_not_called()
        assert self.rows("status", "failure_reason") == [
            ("fill_public_figure_analysis", 1, "failed", "Write-back failed after 5 attempts: HTTP 502"),
            ("fill_public_figure_analysis", 2, "failed", "Write-back failed after 5 attempts: HTTP 502"),
        ]
