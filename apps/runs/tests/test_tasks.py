import dataclasses
import datetime as dt
import typing
from unittest import mock

from celery.schedules import schedule as interval
from celery.signals import worker_shutting_down
from django.utils import timezone

from apps.api_clients.models import ApiClient
from apps.jobs import registry
from apps.jobs.base import Err, Item, JobQueue, Ok
from apps.jobs.fill_pcode import FILL_PCODE
from apps.jobs.fill_public_figure_analysis import FILL_PUBLIC_FIGURE_ANALYSIS
from apps.runs import cache, drain, queue, tasks
from apps.runs.models import RunEntity
from apps.runs.push import PushedEntity, push_entities
from main.celery import app as celery_app
from main.cronjobs import SCHEDULES, CeleryQueue
from main.testing import TestCase

if typing.TYPE_CHECKING:
    from collections.abc import Sequence

    from apps.jobs.registry import AnyJob


def pcode_entity(entity_id: int) -> PushedEntity:
    return PushedEntity(
        id=entity_id,
        preconditions={"hawk_hash": f"h{entity_id}"},
        input={"lat": float(entity_id), "lon": 85.3, "country_code": "NPL"},
    )


def pfa_entity(entity_id: int) -> PushedEntity:
    return PushedEntity(
        id=entity_id,
        preconditions={"modified_at": "2026-01-02T03:04:05Z", "unrounded_aggregate": 1.5},
        input={
            "iso3": "NPL",
            "year": 2000 + entity_id,
            "cause": "disaster",
            "category": "IDPs",
            "sources": [],
            "source_types": [],
            "hazard_types": [],
            "units": [],
            "household_size_used": False,
        },
    )


class DrainQueueTaskTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.api_client = ApiClient.create(name="helix", token="token")

    @typing.override
    def setUp(self) -> None:
        self.addCleanup(drain.clear_shutdown)

    def push(self, *entity_ids: int) -> None:
        push_entities(
            FILL_PUBLIC_FIGURE_ANALYSIS,
            self.api_client,
            JobQueue.PRIORITY,
            [pfa_entity(entity_id) for entity_id in entity_ids],
        )

    def test_one_task_drains_batch_after_batch_until_the_queue_is_empty(self) -> None:
        assert FILL_PUBLIC_FIGURE_ANALYSIS.batch_size == 10
        self.push(*range(1, 26))

        with mock.patch.object(tasks.drain_queue, "apply_async", wraps=tasks.drain_queue.apply_async) as apply_async:
            tasks.drain_queue.delay()

        # Three batches; the task enqueued itself after each of the first two.
        assert apply_async.call_count == 3
        assert set(RunEntity.objects.values_list("status", flat=True)) == {"ready"}

    def test_a_drain_enqueues_drains_for_free_concurrency_slots_before_it_runs_its_batch(self) -> None:
        batches_running: list[int] = []

        def runner(job: AnyJob, batch: Sequence[Item[typing.Any]]) -> list[Ok[typing.Any] | Err]:
            running = RunEntity.objects.filter(status=RunEntity.Status.PROCESSING).values("claim_id").distinct().count()
            batches_running.append(running)
            return [Ok(FILL_PCODE.output_model(pcode="P", pcode_source="test", pcode_accuracy="ADM1")) for _ in batch]

        job = dataclasses.replace(FILL_PCODE, runner=runner, batch_size=2, concurrency=2)
        push_entities(job, self.api_client, JobQueue.BACKGROUND, [pcode_entity(entity_id) for entity_id in range(1, 6)])

        with mock.patch.object(registry, "JOBS", (job,)):
            tasks.drain_queue.delay()

        assert max(batches_running) == 2
        assert len(batches_running) == 3
        assert set(RunEntity.objects.values_list("status", flat=True)) == {"ready"}

    def test_a_shutting_down_worker_does_not_enqueue_more(self) -> None:
        self.push(*range(1, 26))
        worker_shutting_down.send(sender="worker@host", sig="SIGTERM", how="Warm", exitcode=0)
        assert drain.shutdown_requested()

        with mock.patch.object(tasks.drain_queue, "apply_async") as apply_async:
            tasks.drain_queue()

        apply_async.assert_not_called()
        assert set(RunEntity.objects.values_list("status", flat=True)) == {"queued"}

    def test_drain_runs_on_the_jobs_queue(self) -> None:
        assert celery_app.amqp.router.route({}, tasks.drain_queue.name)["queue"].name == CeleryQueue.jobs.name
        assert celery_app.amqp.router.route({}, tasks.reap_stale_claims.name)["queue"].name == CeleryQueue.default.name

    def test_a_nudge_enqueues_a_drain_that_expires_unstarted_after_two_minutes(self) -> None:
        with mock.patch.object(tasks.drain_queue, "apply_async") as apply_async:
            queue.nudge_drain()
        apply_async.assert_called_once_with(expires=120)

    def test_a_drain_runs_its_claimed_batch_when_the_broker_is_down(self) -> None:
        self.push(*range(1, 26))

        with (
            mock.patch.object(tasks.drain_queue, "apply_async", side_effect=ConnectionError("broker down")),
            self.assertLogs("apps.runs.queue", "WARNING"),
        ):
            tasks.drain_queue()

        assert RunEntity.objects.filter(status=RunEntity.Status.READY).count() == 10
        assert RunEntity.objects.filter(status=RunEntity.Status.QUEUED).count() == 15

    def test_a_failed_nudge_is_logged_and_dropped(self) -> None:
        with (
            mock.patch.object(tasks.drain_queue, "apply_async", side_effect=ConnectionError("broker down")),
            self.assertLogs("apps.runs.queue", "WARNING"),
        ):
            queue.nudge_drain()


class PeriodicTasksTest(TestCase):
    def test_reaper_task_requeues_orphaned_rows(self) -> None:
        with mock.patch("apps.runs.drain.reap_stale_claims", return_value=3) as reap:
            assert tasks.reap_stale_claims() == 3
        reap.assert_called_once_with()

    def test_purge_task_deletes_expired_cache_entries(self) -> None:
        cache.store(FILL_PCODE, 1, {"old": {}}, now=timezone.now() - dt.timedelta(days=400))
        assert tasks.purge_expired_cache() == 1

    def test_schedules(self) -> None:
        drain_entry = SCHEDULES["drain-queue"]
        assert (drain_entry.task, drain_entry.queue, drain_entry.schedule) == (
            "apps.runs.tasks.drain_queue",
            CeleryQueue.jobs,
            interval(run_every=30),
        )
        assert (SCHEDULES["reap-stale-claims"].task, SCHEDULES["reap-stale-claims"].queue) == (
            "apps.runs.tasks.reap_stale_claims",
            CeleryQueue.default,
        )
        assert (SCHEDULES["purge-expired-cache"].task, SCHEDULES["purge-expired-cache"].queue) == (
            "apps.runs.tasks.purge_expired_cache",
            CeleryQueue.default,
        )
