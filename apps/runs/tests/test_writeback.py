import contextlib
import datetime as dt
import pickle
import time
import typing
from unittest import mock

import pytest
from celery.exceptions import Retry
from django.core.cache import cache as django_cache
from django.test import override_settings
from sentry_sdk.integrations.celery import beat as sentry_celery_beat

from apps.api_clients.models import ApiClient
from apps.helix import fake
from apps.helix.writer import HelixBusyError, HelixTooLargeError, HelixWriteError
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
# The bulk-edit line of a ready FILL_PCODE row with a one-digit entity id.
PCODE_LINE = (
    '{"id":1,"fields":{"pcode":"NPL01","pcode_source":"test","pcode_accuracy":"ADM1",'
    '"hawk_processing_needed":false,"hawk_version":3},"preconditions":{"hawk_hash":"h1"}}\n'
)
PCODE_LINE_BYTES = len(PCODE_LINE.encode())
# Twenty CJK characters: 60 bytes in UTF-8, 120 as JSON \u escapes, 20 characters.
NARRATIVE = "洪水" * 10
NARRATIVE_LINE = (
    '{"id":1,"fields":{"event_narrative_hawk":"' + NARRATIVE + '",'
    '"hawk_processing_needed":false,"hawk_version":3},"preconditions":{"hawk_hash":"h1"}}\n'
)
NARRATIVE_LINE_BYTES = len(NARRATIVE_LINE.encode())
# The bulk-edit line of a ready FILL_PUBLIC_FIGURE_ANALYSIS row with a one-digit entity id.
ANALYSIS_LINE_BYTES = len(
    b'{"id":1,"fields":{"public_figure_analysis_hawk":"Analysis","hawk_processing_needed":false,"hawk_version":3},'
    b'"preconditions":{"hawk_hash":"h1"}}\n',
)
TOO_LARGE = HelixTooLargeError("Edit file is 10485761 bytes, over the limit of 10485760 bytes (HULK_BULK_EDIT_MAX_BYTES).")


class WritebackTestCase(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.api_client = ApiClient.create(name="helix", token="token")

    @typing.override
    def setUp(self) -> None:
        fake.reset()
        self.addCleanup(fake.reset)
        django_cache.clear()
        self.addCleanup(django_cache.clear)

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
            updated_at=ready_at,
        )
        return run

    def rows(self, *fields: str) -> list[tuple[typing.Any, ...]]:
        return list(RunEntity.objects.order_by("job", "entity_id").values_list("job", "entity_id", *fields))

    def flush(self) -> None:
        with mock.patch("django.utils.timezone.now", return_value=NOW):
            writeback.flush()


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
        assert writeback.last_flush() == {"at": NOW, "outcome": "ok", "written": 3, "failed_too_large": 0}

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=2)
    def test_rows_are_written_in_chunks_oldest_first(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3)
        self.ready(FILL_PCODE, 4, 5, ready_at=NOW - dt.timedelta(hours=1))

        self.flush()

        assert [[entity["id"] for entity in call.entities] for call in fake.calls()] == [[4, 5], [1, 2], [3]]
        assert {status for _, _, status in self.rows("status")} == {"sent"}

    def test_ready_priority_rows_are_written_first(self) -> None:
        self.ready(FILL_PCODE, 1, ready_at=NOW - dt.timedelta(hours=1))
        self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 2, queue=JobQueue.PRIORITY)

        self.flush()

        assert [(call.trigger_action, call.name) for call in fake.calls()] == [
            ("fill_public_figure_analysis", "hawk:fill_public_figure_analysis:flush:2026-12-04T10:00:00Z"),
            ("fill_pcode", "hawk:fill_pcode:flush:2026-12-04T10:00:00Z"),
        ]
        assert {status for _, _, status in self.rows("status")} == {"sent"}

    def test_unfinished_rows_are_left_alone(self) -> None:
        with mock.patch("apps.runs.queue.nudge_drain"):
            push_entities(FILL_PCODE, self.api_client, JobQueue.BACKGROUND, [PushedEntity(id=2, preconditions={}, input={})])

        self.flush()

        assert fake.calls() == []
        assert self.rows("status") == [("fill_pcode", 2, "queued")]
        assert writeback.last_flush() == {"at": NOW, "outcome": "nothing to write", "written": 0, "failed_too_large": 0}

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=1)
    def test_a_busy_helix_defers_the_rest_of_the_tick(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3)

        with (
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[41, HelixBusyError("import 41 in progress")]),
            self.assertNoLogs("apps.runs.writeback", "WARNING"),
        ):
            self.flush()

        assert self.rows("status", "bulk_import_id") == [
            ("fill_pcode", 1, "sent", 41),
            ("fill_pcode", 2, "ready", None),
            ("fill_pcode", 3, "ready", None),
        ]
        assert writeback.last_flush() == {"at": NOW, "outcome": "deferred: helix busy", "written": 1, "failed_too_large": 0}

    def test_a_busy_helix_never_fails_priority_rows(self) -> None:
        self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        RunEntity.objects.update(write_attempts=4)
        fake.raise_next(HelixBusyError("busy"))

        self.flush()

        assert self.rows("status", "write_attempts") == [("fill_public_figure_analysis", 1, "ready", 4)]
        assert writeback.last_flush() == {"at": NOW, "outcome": "deferred: helix busy", "written": 0, "failed_too_large": 0}

    def test_a_write_error_stops_the_tick_and_rows_stay_ready(self) -> None:
        self.ready(FILL_PCODE, 1)
        self.ready(FILL_EVENT_NARRATIVE, 2)
        fake.raise_next(HelixWriteError("HTTP 502"))

        with self.assertLogs("apps.runs.writeback", "ERROR"):
            self.flush()

        assert fake.calls() == []
        assert {status for _, _, status in self.rows("status")} == {"ready"}
        assert writeback.last_flush() == {"at": NOW, "outcome": "error: HTTP 502", "written": 0, "failed_too_large": 0}

    def test_a_write_error_counts_against_priority_rows_until_they_fail(self) -> None:
        self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)
        RunEntity.objects.filter(entity_id=2).update(write_attempts=4)
        fake.raise_next(HelixWriteError("HTTP 502"))

        with self.assertLogs("apps.runs.writeback", "ERROR"):
            self.flush()

        assert self.rows("status", "write_attempts", "failure_reason") == [
            ("fill_public_figure_analysis", 1, "ready", 1, ""),
            ("fill_public_figure_analysis", 2, "failed", 5, "Write-back failed after 5 attempts: HTTP 502"),
        ]

    def test_the_tick_is_skipped_while_another_write_holds_the_lock(self) -> None:
        self.ready(FILL_PCODE, 1)

        with locks.AdvisoryLockConnection() as holder:
            assert holder.try_lock(locks.WRITEBACK_LOCK_KEY)
            self.flush()

        assert fake.calls() == []
        assert self.rows("status") == [("fill_pcode", 1, "ready")]
        assert writeback.last_flush() == {
            "at": NOW,
            "outcome": "skipped: another write-back holds the lock",
            "written": 0,
            "failed_too_large": 0,
        }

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


class WriteSizeTest(WritebackTestCase):
    def written_ids(self) -> list[list[int]]:
        return [[entity["id"] for entity in call.entities] for call in fake.calls()]

    def priority_ids(self, run: Run) -> list[int]:
        return list(RunEntity.objects.filter(run=run).order_by("entity_id").values_list("pk", flat=True))

    def refuse_size(self, *entity_ids: int) -> None:
        """Make Helix refuse a flush of `entity_ids` (ready background FILL_PCODE rows) as too large."""
        self.ready(FILL_PCODE, *entity_ids)
        with (
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[TOO_LARGE]),
            self.assertLogs("apps.runs.writeback", "WARNING"),
        ):
            self.flush()
        RunEntity.objects.all().delete()

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=2 * PCODE_LINE_BYTES)
    def test_rows_are_written_in_chunks_capped_by_bytes(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3, 4, 5)

        self.flush()

        assert self.written_ids() == [[1, 2], [3, 4], [5]]
        assert {status for _, _, status in self.rows("status")} == {"sent"}

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=2 * NARRATIVE_LINE_BYTES)
    def test_non_ascii_text_is_measured_in_utf8_bytes(self) -> None:
        self.ready(FILL_EVENT_NARRATIVE, 1, 2, 3)
        RunEntity.objects.update(output={"event_narrative_hawk": NARRATIVE})

        self.flush()

        assert self.written_ids() == [[1, 2], [3]]

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=2)
    def test_chunks_of_one_job_in_one_tick_get_numbered_names(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3)
        self.ready(FILL_EVENT_NARRATIVE, 4)

        self.flush()

        assert [call.name for call in fake.calls()] == [
            "hawk:fill_event_narrative:flush:2026-12-04T10:00:00Z",
            "hawk:fill_pcode:flush:2026-12-04T10:00:00Z:1",
            "hawk:fill_pcode:flush:2026-12-04T10:00:00Z:2",
        ]

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=PCODE_LINE_BYTES)
    def test_a_row_whose_line_is_over_the_cap_fails_and_the_rest_are_written(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3)
        RunEntity.objects.filter(entity_id=2).update(output={**OUTPUTS[FILL_PCODE.name], "pcode": "NPL0123"})

        with self.assertLogs("apps.runs.writeback", "ERROR"):
            self.flush()

        assert self.written_ids() == [[1], [3]]
        assert self.rows("status", "failure_reason") == [
            ("fill_pcode", 1, "sent", ""),
            (
                "fill_pcode",
                2,
                "failed",
                f"Bulk-edit line is {PCODE_LINE_BYTES + 2} bytes, over HAWK_WRITEBACK_MAX_BYTES ({PCODE_LINE_BYTES})",
            ),
            ("fill_pcode", 3, "sent", ""),
        ]
        assert writeback.last_flush() == {
            "at": NOW,
            "outcome": "partial: 1 failed as too large",
            "written": 2,
            "failed_too_large": 1,
        }

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=PCODE_LINE_BYTES)
    def test_rows_over_the_cap_fail_with_one_sentry_event(self) -> None:
        self.ready(FILL_PCODE, 1, 2, 3)
        RunEntity.objects.update(output={**OUTPUTS[FILL_PCODE.name], "pcode": "NPL0123"})

        with capture_sentry() as envelopes, self.assertLogs("apps.runs.writeback", "ERROR"):
            self.flush()

        assert fake.calls() == []
        events = [item.payload.json or {} for envelope in envelopes for item in envelope.items if item.type == "event"]
        assert [event["logentry"]["formatted"] for event in events] == [
            "3 entities failed: too large to write back to Helix",
        ]

    def test_a_size_refusal_lowers_the_cap_and_defers_the_tick(self) -> None:
        self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)
        self.ready(FILL_PCODE, 3)
        RunEntity.objects.filter(job=FILL_PUBLIC_FIGURE_ANALYSIS.name).update(write_attempts=4)

        with (
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[TOO_LARGE]) as write,
            self.assertLogs("apps.runs.writeback", "WARNING"),
        ):
            self.flush()

        [call] = write.call_args_list
        assert [entity["id"] for entity in call.args[2]] == [1, 2]
        assert self.rows("status", "write_attempts") == [
            ("fill_pcode", 3, "ready", 0),
            ("fill_public_figure_analysis", 1, "ready", 4),
            ("fill_public_figure_analysis", 2, "ready", 4),
        ]
        # Half of the refused file of two lines.
        assert writeback.size_cap() == {"max_bytes": ANALYSIS_LINE_BYTES, "learned": True}
        assert writeback.last_flush() == {
            "at": NOW,
            "outcome": f"deferred: helix refused size, cap lowered to {ANALYSIS_LINE_BYTES} bytes",
            "written": 0,
            "failed_too_large": 0,
        }

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=4)
    def test_the_next_tick_writes_within_the_lowered_cap(self) -> None:
        self.refuse_size(1, 2, 3, 4)
        assert writeback.size_cap() == {"max_bytes": 2 * PCODE_LINE_BYTES, "learned": True}
        self.ready(FILL_PCODE, 5, 6, 7, 8)

        self.flush()

        assert self.written_ids() == [[5, 6], [7, 8]]
        assert writeback.last_flush() == {"at": NOW, "outcome": "ok", "written": 4, "failed_too_large": 0}

    def test_the_learned_cap_lasts_a_day(self) -> None:
        self.refuse_size(1, 2)
        assert writeback.size_cap() == {"max_bytes": PCODE_LINE_BYTES, "learned": True}

        with mock.patch("time.time", return_value=time.time() + 24 * 3600 + 1):
            assert writeback.size_cap() == {"max_bytes": 8_000_000, "learned": False}

    def test_the_configured_cap_applies_when_it_is_lower(self) -> None:
        self.refuse_size(1, 2)

        with override_settings(HAWK_WRITEBACK_MAX_BYTES=PCODE_LINE_BYTES - 1):
            assert writeback.size_cap() == {"max_bytes": PCODE_LINE_BYTES - 1, "learned": False}

    def test_a_row_over_the_learned_cap_is_written_alone(self) -> None:
        self.refuse_size(1, 2)
        self.ready(FILL_PCODE, 3, 4, 5)
        RunEntity.objects.filter(entity_id=4).update(output={**OUTPUTS[FILL_PCODE.name], "pcode": "NPL0123"})

        self.flush()

        assert self.written_ids() == [[3], [4], [5]]
        assert {status for _, _, status in self.rows("status")} == {"sent"}

    def test_a_single_row_helix_refuses_as_too_large_fails_and_the_flush_goes_on(self) -> None:
        self.ready(FILL_PCODE, 1, ready_at=NOW - dt.timedelta(minutes=5))
        self.ready(FILL_EVENT_NARRATIVE, 2)

        with (
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[TOO_LARGE, 41]),
            self.assertLogs("apps.runs.writeback", "ERROR"),
        ):
            self.flush()

        assert self.rows("status", "bulk_import_id", "failure_reason") == [
            ("fill_event_narrative", 2, "sent", 41, ""),
            ("fill_pcode", 1, "failed", None, f"Helix refused the row as too large: {TOO_LARGE}"),
        ]
        assert writeback.size_cap() == {"max_bytes": 8_000_000, "learned": False}
        assert writeback.last_flush() == {
            "at": NOW,
            "outcome": "partial: 1 failed as too large",
            "written": 1,
            "failed_too_large": 1,
        }

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=2 * PCODE_LINE_BYTES)
    def test_a_flush_reads_rows_in_small_batches(self) -> None:
        self.ready(FILL_PCODE, *range(1, 301))
        loaded: list[int] = []
        from_db = RunEntity.from_db

        def counting_from_db(*args: typing.Any) -> RunEntity:
            loaded.append(1)
            return from_db(*args)

        with (
            mock.patch.object(RunEntity, "from_db", counting_from_db),
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[41, HelixBusyError("busy")]),
        ):
            self.flush()

        assert len(loaded) < 300

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=2 * PCODE_LINE_BYTES)
    def test_a_priority_write_is_capped_by_bytes(self) -> None:
        run = self.ready(FILL_PCODE, 1, 2, 3, queue=JobQueue.PRIORITY)

        with mock.patch("django.utils.timezone.now", return_value=NOW):
            assert writeback.write_priority(self.priority_ids(run)) == 3

        assert self.written_ids() == [[1, 2], [3]]
        assert [call.name for call in fake.calls()] == [
            f"hawk:fill_pcode:{run.public_id}:2026-12-04T10:00:00Z:1",
            f"hawk:fill_pcode:{run.public_id}:2026-12-04T10:00:00Z:2",
        ]

    def test_a_priority_write_helix_refuses_as_too_large_lowers_the_cap(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)

        with (
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[TOO_LARGE]),
            self.assertLogs("apps.runs.writeback", "WARNING"),
            pytest.raises(HelixTooLargeError),
        ):
            writeback.write_priority(self.priority_ids(run))

        assert self.rows("status", "write_attempts") == [
            ("fill_public_figure_analysis", 1, "ready", 0),
            ("fill_public_figure_analysis", 2, "ready", 0),
        ]
        assert writeback.size_cap()["learned"] is True

    def test_a_single_priority_row_helix_refuses_as_too_large_fails(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        self.ready(FILL_PCODE, 2, queue=JobQueue.PRIORITY)
        ids = [*self.priority_ids(run), *RunEntity.objects.filter(job=FILL_PCODE.name).values_list("pk", flat=True)]

        with (
            mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[TOO_LARGE, 41]),
            self.assertLogs("apps.runs.writeback", "ERROR"),
        ):
            assert writeback.write_priority(ids) == 1

        assert self.rows("status", "failure_reason") == [
            ("fill_pcode", 2, "sent", ""),
            ("fill_public_figure_analysis", 1, "failed", f"Helix refused the row as too large: {TOO_LARGE}"),
        ]
        assert writeback.size_cap()["learned"] is False

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=PCODE_LINE_BYTES)
    def test_priority_rows_over_the_cap_fail_with_one_sentry_event(self) -> None:
        run = self.ready(FILL_PCODE, 1, 2, queue=JobQueue.PRIORITY)
        RunEntity.objects.update(output={**OUTPUTS[FILL_PCODE.name], "pcode": "NPL0123"})

        with capture_sentry() as envelopes, self.assertLogs("apps.runs.writeback", "ERROR"):
            writeback.write_priority(self.priority_ids(run))

        events = [item.payload.json or {} for envelope in envelopes for item in envelope.items if item.type == "event"]
        assert [event["logentry"]["formatted"] for event in events] == [
            "2 entities failed: too large to write back to Helix",
        ]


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

        assert self.rows("status", "write_attempts") == [("fill_public_figure_analysis", 1, "ready", 0)]

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=2)
    def test_a_stop_after_progress_enqueues_a_fresh_write_for_the_rest(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, 3, 4, queue=JobQueue.PRIORITY)
        ids = self.priority_ids(run)

        for failure in (HelixBusyError("busy"), TOO_LARGE, HelixWriteError("HTTP 502")):
            RunEntity.objects.filter(run=run).update(status=RunEntity.Status.READY)
            django_cache.clear()
            with (
                self.subTest(failure=failure),
                mock.patch.object(fake.FakeHelixWriter, "write", side_effect=[41, failure]),
                mock.patch.object(tasks.write_priority, "apply_async") as apply_async,
                mock.patch.object(tasks.write_priority, "retry") as retry,
                self.assertLogs("apps.runs", "INFO"),
            ):
                tasks.write_priority.apply(args=(ids,), retries=4)

                retry.assert_not_called()
                apply_async.assert_called_once_with(args=(ids[2:],), countdown=30)

    @override_settings(HAWK_WRITEBACK_MAX_ENTITIES=1)
    def test_priority_rows_are_read_again_for_each_chunk(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)
        ids = self.priority_ids(run)

        def write_while_a_newer_row_becomes_ready(*_: typing.Any) -> int:
            self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 2, queue=JobQueue.PRIORITY)
            return 41

        with mock.patch.object(fake.FakeHelixWriter, "write", side_effect=write_while_a_newer_row_becomes_ready) as write:
            assert writeback.write_priority(ids) == 1

        [call] = write.call_args_list
        assert [entity["id"] for entity in call.args[2]] == [1]
        assert list(RunEntity.objects.order_by("pk").values_list("entity_id", "status")) == [
            (1, "sent"),
            (2, "superseded"),
            (2, "ready"),
        ]

    def test_a_busy_helix_at_the_last_try_leaves_the_rows_ready_for_the_flush(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        fake.raise_next(HelixBusyError("busy"))

        with (
            mock.patch.object(tasks.write_priority, "retry") as retry,
            self.assertNoLogs("apps.runs", "WARNING"),
        ):
            tasks.write_priority.apply(args=(self.priority_ids(run),), retries=4)

        retry.assert_not_called()
        assert self.rows("status", "write_attempts") == [("fill_public_figure_analysis", 1, "ready", 0)]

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

    def test_the_held_write_lock_at_the_last_try_leaves_the_rows_ready(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)

        with (
            locks.AdvisoryLockConnection() as holder,
            mock.patch.object(tasks.write_priority, "retry") as retry,
        ):
            holder.try_lock(locks.WRITEBACK_LOCK_KEY)
            tasks.write_priority.apply(args=(self.priority_ids(run),), retries=4)

        retry.assert_not_called()
        assert self.rows("status") == [("fill_public_figure_analysis", 1, "ready")]

    def test_a_write_error_is_retried_and_counts_against_the_rows(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        fake.raise_next(HelixWriteError("HTTP 502"))

        with (
            mock.patch.object(tasks.write_priority, "retry", side_effect=Retry()) as retry,
            pytest.raises(Retry),
        ):
            tasks.write_priority.apply(args=(self.priority_ids(run),), retries=1)

        assert retry.call_args.kwargs["countdown"] == 60
        assert self.rows("status", "write_attempts") == [("fill_public_figure_analysis", 1, "ready", 1)]

    def test_rows_fail_at_the_last_write_error(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, 2, queue=JobQueue.PRIORITY)
        RunEntity.objects.update(write_attempts=4)
        fake.raise_next(HelixWriteError("HTTP 502"))

        with (
            mock.patch.object(tasks.write_priority, "retry", side_effect=Retry()),
            self.assertLogs("apps.runs.writeback", "ERROR"),
            contextlib.suppress(Retry),
        ):
            tasks.write_priority.apply(args=(self.priority_ids(run),))

        assert self.rows("status", "failure_reason") == [
            ("fill_public_figure_analysis", 1, "failed", "Write-back failed after 5 attempts: HTTP 502"),
            ("fill_public_figure_analysis", 2, "failed", "Write-back failed after 5 attempts: HTTP 502"),
        ]


class LatestPushWinsTest(WritebackTestCase):
    def row_ids(self, *runs: Run) -> list[int]:
        return list(RunEntity.objects.filter(run__in=runs).order_by("pk").values_list("pk", flat=True))

    def statuses(self) -> list[tuple[int, str, int | None]]:
        return list(RunEntity.objects.order_by("pk").values_list("pk", "status", "superseded_by"))

    def test_only_the_newest_ready_row_of_an_entity_is_flushed(self) -> None:
        older = self.ready(FILL_PCODE, 1, 2)
        newer = self.ready(FILL_PCODE, 1)

        self.flush()

        [call] = fake.calls()
        assert sorted(entity["id"] for entity in call.entities) == [1, 2]
        [older_1, older_2, newer_1] = self.row_ids(older, newer)
        assert self.statuses() == [(older_1, "superseded", newer_1), (older_2, "sent", None), (newer_1, "sent", None)]

    def test_a_priority_write_sends_only_the_newest_ready_row_of_an_entity(self) -> None:
        older = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        newer = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)

        writeback.write_priority(self.row_ids(older, newer))

        [call] = fake.calls()
        assert [entity["id"] for entity in call.entities] == [1]
        [older_1, newer_1] = self.row_ids(older, newer)
        assert self.statuses() == [(older_1, "superseded", newer_1), (newer_1, "sent", None)]

    def test_an_older_row_is_never_sent_after_a_newer_one(self) -> None:
        older = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        newer = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        writeback.write_priority(self.row_ids(newer))

        writeback.write_priority(self.row_ids(older))
        self.flush()

        assert len(fake.calls()) == 1
        [older_1, newer_1] = self.row_ids(older, newer)
        assert self.statuses() == [(older_1, "superseded", newer_1), (newer_1, "sent", None)]

    def test_rows_are_read_after_the_write_lock_is_taken(self) -> None:
        run = self.ready(FILL_PUBLIC_FIGURE_ANALYSIS, 1, queue=JobQueue.PRIORITY)
        try_lock = locks.AdvisoryLockConnection.try_lock

        def try_lock_after_another_write(lock_connection: locks.AdvisoryLockConnection, *key: int) -> bool:
            # Another write-back sent the rows while this one waited for the lock.
            RunEntity.objects.filter(run=run).update(status=RunEntity.Status.SENT, bulk_import_id=40)
            return try_lock(lock_connection, *key)

        with mock.patch.object(locks.AdvisoryLockConnection, "try_lock", try_lock_after_another_write):
            assert writeback.write_priority(self.row_ids(run)) == 0

        assert fake.calls() == []

    def test_rows_ready_too_long_fail_only_while_the_flush_holds_the_write_lock(self) -> None:
        self.ready(FILL_PCODE, 1, ready_at=NOW - dt.timedelta(hours=25))

        with locks.AdvisoryLockConnection() as holder:
            assert holder.try_lock(locks.WRITEBACK_LOCK_KEY)
            self.flush()

        assert self.rows("status") == [("fill_pcode", 1, "ready")]
