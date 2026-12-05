import dataclasses
import multiprocessing
import os
import time
import typing
import warnings
from unittest import mock

from django.db import connection
from django.test import override_settings

from apps.api_clients.models import ApiClient
from apps.jobs.base import Err, Item, JobQueue, Ok
from apps.jobs.fill_event_narrative import FILL_EVENT_NARRATIVE, FillEventNarrativeOutput
from apps.jobs.fill_pcode import FILL_PCODE, FillPcodeInput, FillPcodeOutput
from apps.runs import cache, drain, locks
from apps.runs.models import RunEntity
from apps.runs.push import PushedEntity, push_entities
from main.testing import TestCase

if typing.TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from apps.jobs.registry import AnyJob


def pcode_output(item: Item[FillPcodeInput]) -> FillPcodeOutput:
    return FillPcodeOutput(pcode=f"P{item.input.lat}", pcode_source="test", pcode_accuracy="ADM1")


class Runner:
    """Job runner that records each batch and answers with `result` per item.

    `before_next_run` registers a function that runs once, inside the next batch.
    """

    def __init__(self, result: Callable[[Item[typing.Any]], Ok[typing.Any] | Err] | None = None) -> None:
        self.batches: list[list[int]] = []
        self.result = result or (lambda item: Ok(pcode_output(item)))
        self._hooks: list[Callable[[], None]] = []

    def before_next_run(self, hook: Callable[[], None]) -> None:
        self._hooks.append(hook)

    def __call__(self, job: AnyJob, batch: Sequence[Item[typing.Any]]) -> list[Ok[typing.Any] | Err]:
        self.batches.append([item.entity_id for item in batch])
        hooks, self._hooks = self._hooks, []
        for hook in hooks:
            hook()
        return [self.result(item) for item in batch]


def pcode_entity(entity_id: int) -> PushedEntity:
    return PushedEntity(
        id=entity_id,
        preconditions={"hawk_hash": f"h{entity_id}"},
        input={"lat": float(entity_id), "lon": 85.3, "country_code": "NPL"},
    )


def event_entity(entity_id: int) -> PushedEntity:
    return PushedEntity(
        id=entity_id,
        preconditions={"hawk_hash": f"h{entity_id}"},
        input={
            "name": f"Event {entity_id}",
            "start_date": "2024-07-01",
            "end_date": "2024-07-20",
            "countries": ["NPL"],
            "cause": "disaster",
        },
    )


class DrainTestCase(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.api_client = ApiClient.create(name="helix", token="token")

    @typing.override
    def setUp(self) -> None:
        self.runner = Runner()
        self.job = dataclasses.replace(FILL_PCODE, runner=self.runner, batch_size=2, concurrency=1)
        self.event_runner = Runner(lambda item: Ok(FillEventNarrativeOutput(event_narrative_hawk=item.input.name)))
        self.event_job = dataclasses.replace(FILL_EVENT_NARRATIVE, runner=self.event_runner)

    def push(self, *entity_ids: int, queue: JobQueue = JobQueue.BACKGROUND, job: AnyJob | None = None) -> None:
        job = job or self.job
        entity = event_entity if job.name == FILL_EVENT_NARRATIVE.name else pcode_entity
        push_entities(job, self.api_client, queue, [entity(entity_id) for entity_id in entity_ids])

    def drain_once(self, *jobs: AnyJob) -> bool:
        return drain.drain_once(jobs or (self.job,))

    def rows(self, *fields: str) -> list[tuple[typing.Any, ...]]:
        return list(
            RunEntity.objects.exclude(status=RunEntity.Status.SUPERSEDED)
            .order_by("entity_id", "pk")
            .values_list("entity_id", *fields),
        )


class DrainTest(DrainTestCase):
    def test_a_batch_becomes_ready_with_its_output(self) -> None:
        self.push(1, 2)

        assert self.drain_once() is True

        assert self.runner.batches == [[1, 2]]
        assert self.rows("status", "output", "job_version", "cache_hit", "attempts") == [
            (1, "ready", {"pcode": "P1.0", "pcode_source": "test", "pcode_accuracy": "ADM1"}, self.job.version, False, 1),
            (2, "ready", {"pcode": "P2.0", "pcode_source": "test", "pcode_accuracy": "ADM1"}, self.job.version, False, 1),
        ]
        assert RunEntity.objects.filter(ready_at__isnull=True).count() == 0
        assert not locks.is_locked(2, 1)
        assert not locks.is_locked(2, 2)

    def test_nothing_queued_claims_nothing(self) -> None:
        assert self.drain_once() is False
        assert self.runner.batches == []

    def test_no_lock_connection_is_opened_when_nothing_is_claimable(self) -> None:
        with mock.patch.object(locks.psycopg, "connect", wraps=locks.psycopg.connect) as connect:
            assert self.drain_once() is False
            connect.assert_not_called()
            self.push(1)
            assert self.drain_once() is True
        connect.assert_called_once()


class ClaimTest(DrainTestCase):
    def test_priority_rows_are_claimed_first_then_the_oldest(self) -> None:
        self.push(1, 2, 3)
        self.push(5, 4, queue=JobQueue.PRIORITY)

        while self.drain_once():
            pass

        assert self.runner.batches == [[5, 4], [1, 2], [3]]

    def test_a_job_at_its_concurrency_is_skipped(self) -> None:
        self.push(1, 2, 3)
        self.push(7, job=self.event_job)
        nested_claims: list[bool] = []
        self.runner.before_next_run(lambda: nested_claims.append(self.drain_once(self.job, self.event_job)))

        assert self.drain_once(self.job) is True

        # While the first fill_pcode batch ran (concurrency 1), a second drain claimed the other job only.
        assert nested_claims == [True]
        assert self.runner.batches == [[1, 2]]
        assert self.event_runner.batches == [[7]]

    def test_an_entity_being_processed_is_not_claimed_again(self) -> None:
        job = dataclasses.replace(self.job, concurrency=2)
        self.push(1, job=job)
        nested_claims: list[bool] = []

        def push_again_and_drain() -> None:
            self.push(1, 2, job=job)
            nested_claims.append(self.drain_once(job))

        self.runner.before_next_run(push_again_and_drain)

        assert self.drain_once(job) is True

        assert nested_claims == [True]
        assert self.runner.batches == [[1], [2]]
        assert self.rows("status") == [(1, "ready"), (1, "queued"), (2, "ready")]


class LatestPushWinsTest(DrainTestCase):
    def all_rows(self) -> list[tuple[int, str, int | None]]:
        return list(RunEntity.objects.order_by("pk").values_list("pk", "status", "superseded_by"))

    def test_an_older_queued_row_is_superseded_at_claim_and_never_run(self) -> None:
        self.push(1)
        self.push(1)
        # A queued row beside a newer one, as a requeue racing a push leaves it.
        older = RunEntity.objects.order_by("pk").first()
        assert older is not None
        RunEntity.objects.filter(pk=older.pk).update(status=RunEntity.Status.QUEUED, superseded_by=None)

        assert self.drain_once() is True

        assert self.runner.batches == [[1]]
        [(older_pk, older_status, superseded_by), (newer_pk, newer_status, _)] = self.all_rows()
        assert (older_pk, older_status, superseded_by) == (older.pk, "superseded", newer_pk)
        assert newer_status == "ready"

    def test_a_lost_claim_with_a_newer_push_is_superseded_not_requeued(self) -> None:
        self.push(1)
        with locks.AdvisoryLockConnection() as lock_connection:
            drain.claim_batch(lock_connection, [self.job])
            self.push(1)

        with self.assertLogs("apps.runs.drain", "WARNING"):
            assert drain.reap_stale_claims() == 0

        [(_, older_status, superseded_by), (newer_pk, newer_status, _)] = self.all_rows()
        assert (older_status, superseded_by, newer_status) == ("superseded", newer_pk, "queued")
        assert self.drain_once() is True
        assert self.runner.batches == [[1]]

    def test_a_batch_requeued_at_shutdown_with_a_newer_push_is_superseded(self) -> None:
        self.addCleanup(drain.clear_shutdown)
        self.push(1, 2)
        with locks.AdvisoryLockConnection() as lock_connection:
            batch = drain.claim_batch(lock_connection, [self.job])
            assert batch is not None
            self.push(1)
            drain.request_shutdown()
            drain.process_batch(lock_connection, batch)
        drain.clear_shutdown()

        assert self.all_rows() == [
            (mock.ANY, "superseded", self.all_rows()[2][0]),
            (mock.ANY, "queued", None),
            (mock.ANY, "queued", None),
        ]
        while self.drain_once():
            pass
        assert self.runner.batches == [[2, 1]]


class ResultTest(DrainTestCase):
    def test_a_cached_output_skips_the_job(self) -> None:
        self.push(1)
        self.drain_once()
        # Entity 2 has the input of entity 1, so the same cache key.
        push_entities(self.job, self.api_client, JobQueue.BACKGROUND, [pcode_entity(1)._replace(id=2), pcode_entity(3)])

        assert self.drain_once() is True

        assert self.runner.batches == [[1], [3]]
        assert self.rows("status", "cache_hit", "output__pcode", "job_version") == [
            (1, "ready", False, "P1.0", self.job.version),
            (2, "ready", True, "P1.0", self.job.version),
            (3, "ready", False, "P3.0", self.job.version),
        ]

    def test_failed_results_are_not_cached(self) -> None:
        self.runner.result = lambda item: Err("no admin area") if item.entity_id == 1 else Ok(pcode_output(item))
        self.push(1, 2)

        self.drain_once()
        self.runner.result = lambda item: Ok(pcode_output(item))
        self.push(1, 2)
        self.drain_once()

        assert self.runner.batches == [[1, 2], [1]]
        assert self.rows("status", "failure_reason", "cache_hit") == [
            (1, "failed", "no admin area", False),
            (1, "ready", "", False),
            (2, "ready", "", False),
            (2, "ready", "", True),
        ]
        assert not locks.is_locked(2, 1)

    def test_a_job_exception_fails_the_rows_it_ran_on(self) -> None:
        self.push(1)
        self.drain_once()
        self.push(1, 2)

        def explode(item: Item[typing.Any]) -> Ok[typing.Any]:
            raise RuntimeError("model server down")

        self.runner.result = explode
        with self.assertLogs("apps.runs.drain", "ERROR"):
            assert self.drain_once() is True

        assert self.rows("status", "failure_reason", "cache_hit") == [
            (1, "ready", "", False),
            (1, "ready", "", True),
            (2, "failed", "RuntimeError: model server down", False),
        ]
        assert not locks.is_locked(2, 2)

    def test_an_input_the_job_no_longer_accepts_fails_its_row(self) -> None:
        push_entities(
            self.job, self.api_client, JobQueue.BACKGROUND, [pcode_entity(1)._replace(input={"lat": 1.0}), pcode_entity(2)]
        )

        assert self.drain_once() is True

        assert self.runner.batches == [[2]]
        assert self.rows("status", "failure_reason") == [
            (1, "failed", mock.ANY),
            (2, "ready", ""),
        ]
        assert RunEntity.objects.get(entity_id=1).failure_reason.startswith("Invalid input: ")

    def test_ready_priority_rows_are_handed_to_the_write_back_after_commit(self) -> None:
        self.push(1)
        self.drain_once()
        self.push(1, 2, 3, queue=JobQueue.PRIORITY)
        self.runner.result = lambda item: Err("no") if item.entity_id == 3 else Ok(pcode_output(item))

        with mock.patch("apps.runs.writeback.on_priority_ready") as on_priority_ready:
            with self.captureOnCommitCallbacks() as callbacks:
                self.drain_once()
            on_priority_ready.assert_not_called()
            for callback in callbacks:
                callback()

        ready = RunEntity.objects.filter(queue=JobQueue.PRIORITY, status=RunEntity.Status.READY).order_by("entity_id")
        on_priority_ready.assert_called_once_with([row.pk for row in ready])
        assert [row.entity_id for row in ready] == [1, 2]

    def test_background_rows_are_left_to_the_flush(self) -> None:
        self.push(1)
        with (
            mock.patch("apps.runs.writeback.on_priority_ready") as on_priority_ready,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.drain_once()
        on_priority_ready.assert_not_called()


def terminate_lock_connections() -> None:
    """End every advisory lock session, as a lost network connection does."""
    with connection.cursor() as cursor:
        # pg_stat_activity is a snapshot per transaction, and the test case runs in one transaction.
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE application_name = %s",
            [locks.APPLICATION_NAME],
        )


class FenceAndReaperTest(DrainTestCase):
    def test_a_result_is_not_written_after_the_claim_is_lost(self) -> None:
        self.push(1, 2)
        self.runner.before_next_run(terminate_lock_connections)

        with self.assertLogs("apps.runs.drain", "WARNING"):
            assert self.drain_once() is True

        assert self.rows("status", "output") == [(1, "processing", None), (2, "processing", None)]

    def test_another_claim_of_the_row_is_left_untouched(self) -> None:
        self.push(1)

        def lose_and_reclaim() -> None:
            terminate_lock_connections()
            assert drain.reap_stale_claims() == 1
            nested_claims.append(self.drain_once(dataclasses.replace(self.job, runner=Runner(lambda item: Err("second")))))

        nested_claims: list[bool] = []
        self.runner.before_next_run(lose_and_reclaim)

        with self.assertLogs("apps.runs.drain", "WARNING"):
            self.drain_once()

        assert nested_claims == [True]
        assert self.rows("status", "failure_reason", "attempts") == [(1, "failed", "second", 2)]

    def test_a_worker_that_lost_its_claim_does_not_fill_the_cache(self) -> None:
        self.push(1)
        self.runner.before_next_run(terminate_lock_connections)

        with self.assertLogs("apps.runs.drain", "WARNING"):
            self.drain_once()

        key = cache.cache_key(self.job, FillPcodeInput.model_validate(pcode_entity(1).input))
        assert cache.lookup(self.job, self.job.version, [key]) == {}

    def test_reaper_requeues_processing_rows_without_a_lock_holder(self) -> None:
        self.push(1, 2)
        self.push(3, job=self.event_job)
        with locks.AdvisoryLockConnection() as lock_connection:
            drain.claim_batch(lock_connection, [self.job])
            with locks.AdvisoryLockConnection() as held:
                drain.claim_batch(held, [self.event_job])
                assert drain.reap_stale_claims() == 0
                lock_connection.close()

                assert drain.reap_stale_claims() == 2

                assert self.rows("status", "attempts", "claimed_at") == [
                    (1, "queued", 1, None),
                    (2, "queued", 1, None),
                    (3, "processing", 1, mock.ANY),
                ]

    @override_settings(HAWK_MAX_CLAIM_ATTEMPTS=2)
    def test_reaper_fails_a_row_whose_worker_died_max_attempts_times(self) -> None:
        self.push(1)
        for _ in range(2):
            with locks.AdvisoryLockConnection() as lock_connection:
                drain.claim_batch(lock_connection, [self.job])
            with self.assertLogs("apps.runs.drain", "WARNING"):
                drain.reap_stale_claims()

        assert self.rows("status", "attempts", "failure_reason") == [
            (1, "failed", 2, "Exceeded max attempts (worker died 2 times)"),
        ]
        assert self.drain_once() is False

    def test_a_queued_row_at_max_attempts_is_failed_instead_of_claimed(self) -> None:
        self.push(1, 2)
        RunEntity.objects.filter(entity_id=1).update(attempts=3)

        assert self.drain_once() is True

        assert self.runner.batches == [[2]]
        assert self.rows("status", "attempts", "failure_reason") == [
            (1, "failed", 3, "Exceeded max attempts (worker died 3 times)"),
            (2, "ready", 1, ""),
        ]


class ShutdownTest(DrainTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(drain.clear_shutdown)

    def test_no_claim_after_shutdown_is_requested(self) -> None:
        self.push(1)
        drain.request_shutdown()

        assert self.drain_once() is False
        assert self.rows("status") == [(1, "queued")]

    def test_a_claimed_batch_goes_back_to_the_queue_at_shutdown(self) -> None:
        self.push(1)
        self.drain_once()
        self.push(1, 2)
        with locks.AdvisoryLockConnection() as lock_connection:
            batch = drain.claim_batch(lock_connection, [self.job])
            assert batch is not None
            drain.request_shutdown()

            drain.process_batch(lock_connection, batch)

            assert not locks.is_locked(2, 2)
        assert self.runner.batches == [[1]]
        # The cached entity is finished; the one the job did not run on is queued, attempts unchanged.
        assert self.rows("status", "cache_hit", "attempts", "claimed_at") == [
            (1, "ready", False, 1, mock.ANY),
            (1, "ready", True, 1, mock.ANY),
            (2, "queued", False, 0, None),
        ]

    def test_the_flag_reaches_worker_processes_forked_before_the_request(self) -> None:
        context = multiprocessing.get_context("fork")
        child = context.Process(target=_exit_when_shutdown_requested)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)  # fork() in a process with threads
            child.start()
        drain.request_shutdown()
        child.join(timeout=10)
        assert child.exitcode == 0


def _exit_when_shutdown_requested() -> None:
    deadline = time.monotonic() + 5
    while not drain.shutdown_requested():
        if time.monotonic() > deadline:
            os._exit(1)
        time.sleep(0.01)
    os._exit(0)
