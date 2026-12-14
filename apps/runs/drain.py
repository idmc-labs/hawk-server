"""Drain the queue: claim a batch of queued entities, run the job, commit each result.

The claim is one short transaction; no row lock is held while the job runs. Liveness comes from
session advisory locks `(entity_type.lock_code, entity_id)` held on a dedicated connection
(apps.runs.locks) for the whole batch: a worker that dies or loses the network loses its locks,
and `reap_stale_claims` puts its `processing` rows back in the queue. Each result is written
only while this worker still holds the entity's lock (the fence check).
"""

import ctypes
import dataclasses
import functools
import logging
import multiprocessing
import typing
import uuid

import pydantic
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Case, CharField, Count, Exists, F, OuterRef, Value, When
from django.db.models.functions import Cast, Concat
from django.utils import timezone

from apps.jobs import registry
from apps.jobs.base import EntityType, Item, JobQueue, Ok
from apps.runs import cache, locks, writeback
from apps.runs.models import RunEntity, supersede_older

if typing.TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from django.db.models import QuerySet

    from apps.jobs.registry import AnyJob

logger = logging.getLogger(__name__)

# Set when the Celery worker starts shutting down (apps.runs.tasks). Shared memory: the prefork
# pool's processes are forked from the main process, which gets SIGTERM and sets the flag.
_shutdown = multiprocessing.RawValue(ctypes.c_bool, False)


def request_shutdown() -> None:
    """Stop claiming. A batch whose job has not started yet goes back to the queue."""
    _shutdown.value = True


def shutdown_requested() -> bool:
    return bool(_shutdown.value)


def clear_shutdown() -> None:
    _shutdown.value = False


@dataclasses.dataclass(frozen=True)
class ClaimedBatch:
    """Rows of one job, marked `processing` under `claim_id`, whose entity locks the claimer holds."""

    job: AnyJob
    claim_id: uuid.UUID
    rows: list[RunEntity]


def drain_once(jobs: Sequence[AnyJob] | None = None, on_claimed: Callable[[], None] | None = None) -> bool:
    """Claim one batch and process it. False when nothing was claimable.

    `on_claimed` runs after the claim commits, before the job runs.
    """
    with locks.AdvisoryLockConnection() as lock_connection:
        batch = claim_batch(lock_connection, jobs or registry.JOBS)
        if batch is None:
            return False
        if on_claimed is not None:
            on_claimed()
        process_batch(lock_connection, batch)
    return True


def has_claimable_work(jobs: Sequence[AnyJob] | None = None) -> bool:
    """Whether a queued row exists for a job below its concurrency."""
    return _claimable(_open_jobs(jobs or registry.JOBS)).exists()


def claim_batch(lock_connection: locks.AdvisoryLockConnection, jobs: Sequence[AnyJob]) -> ClaimedBatch | None:
    """Claim up to `batch_size` queued rows of one job: priority rows first, then the oldest.

    Jobs already running `concurrency` batches are skipped, and so are rows whose entity is being
    processed. A queued row with a newer row of its job and entity is superseded instead, so a
    batch holds one row per entity, the latest push. The entity locks are taken on
    `lock_connection` before the claim commits, so a `processing` row always has a lock holder
    unless its worker is gone.
    """
    if shutdown_requested():
        return None
    jobs_by_name = {job.name: job for job in jobs}
    claimed: list[RunEntity] = []
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [locks.CLAIM_LOCK_KEY])
            queued = RunEntity.objects.filter(status=RunEntity.Status.QUEUED, job__in=jobs_by_name)
            supersede_older(queued)
            _fail_exhausted(queued)
            candidates = _claimable(_open_jobs(jobs))
            job_name = candidates.values_list("job", flat=True).first()
            if job_name is None:
                return None
            job = jobs_by_name[job_name]
            seen: set[tuple[int, int]] = set()
            for row in candidates.filter(job=job.name).select_for_update(skip_locked=True, of=("self",))[: job.batch_size]:
                key = entity_lock_key(row)
                # A session can take an advisory lock it already holds; one row per entity.
                if key not in seen and lock_connection.try_lock(*key):
                    claimed.append(row)
                seen.add(key)
            if not claimed:
                return None
            claim_id = uuid.uuid4()
            now = timezone.now()
            RunEntity.objects.filter(pk__in=[row.pk for row in claimed]).update(
                status=RunEntity.Status.PROCESSING,
                claim_id=claim_id,
                claimed_at=now,
                attempts=F("attempts") + 1,
                updated_at=now,
            )
    except BaseException:
        for row in claimed:
            lock_connection.unlock(*entity_lock_key(row))
        raise
    for row in claimed:
        row.status, row.claim_id, row.claimed_at, row.attempts = RunEntity.Status.PROCESSING, claim_id, now, row.attempts + 1
    return ClaimedBatch(job=job, claim_id=claim_id, rows=claimed)


def process_batch(lock_connection: locks.AdvisoryLockConnection, batch: ClaimedBatch) -> None:
    """Commit cached outputs, run the job on the rest, and commit each result.

    Ready priority rows go to the write-back (apps.runs.writeback.on_priority_ready) once committed.
    """
    ready: list[RunEntity] = []
    try:
        _process_batch(lock_connection, batch, ready)
    finally:
        priority_ids = [row.pk for row in ready if row.queue == JobQueue.PRIORITY]
        if priority_ids:
            transaction.on_commit(functools.partial(writeback.on_priority_ready, priority_ids))


def _process_batch(lock_connection: locks.AdvisoryLockConnection, batch: ClaimedBatch, ready: list[RunEntity]) -> None:
    """Commit cached outputs, run the job on the rest, and commit the results.

    Successful outputs of rows this worker still owns go to the result cache, in the transaction
    that commits them. A job exception fails every row it ran on with the exception text. At
    shutdown, rows the job has not started on go back to the queue with the claim's attempt taken
    back, or are superseded by a newer push; a job already running finishes and its results are
    committed, so the worker's grace period must cover one batch.
    """
    job = batch.job
    job_version = job.version
    items: dict[int, Item[typing.Any]] = {}
    invalid: list[RunEntity] = []
    for row in batch.rows:
        try:
            items[row.pk] = Item(entity_id=row.entity_id, input=job.input_model.model_validate(row.input))
        except pydantic.ValidationError as exc:
            invalid.append(_set(row, status=RunEntity.Status.FAILED, failure_reason=f"Invalid input: {exc}"))
    _finish(lock_connection, batch, invalid, _save)
    rows = [row for row in batch.rows if row.pk in items]
    keys = {row.pk: cache.cache_key(job, items[row.pk].input) for row in rows}
    cached = cache.lookup(job, job_version, keys.values())
    hits = [
        _set(row, status=RunEntity.Status.READY, output=cached[keys[row.pk]], job_version=job_version, cache_hit=True)
        for row in rows
        if keys[row.pk] in cached
    ]
    ready.extend(_finish(lock_connection, batch, hits, _save))
    misses = [row for row in rows if keys[row.pk] not in cached]
    if not misses:
        return
    if shutdown_requested():
        _finish(lock_connection, batch, misses, _requeue)
        return

    try:
        results = job.run([items[row.pk] for row in misses])
    except Exception as exc:
        logger.exception("Job %s failed on a batch of %s entities", job.name, len(misses))
        failure_reason = f"{type(exc).__name__}: {exc}"
        _finish(
            lock_connection,
            batch,
            [_set(row, status=RunEntity.Status.FAILED, failure_reason=failure_reason) for row in misses],
            _save,
        )
        return

    for row, result in zip(misses, results, strict=True):
        if isinstance(result, Ok):
            _set(
                row,
                status=RunEntity.Status.READY,
                output=result.output.model_dump(mode="json"),
                job_version=job_version,
                cache_hit=False,
            )
        else:
            _set(row, status=RunEntity.Status.FAILED, failure_reason=result.reason)

    def save_and_cache(owned: list[RunEntity]) -> None:
        _save(owned)
        succeeded = [row for row in owned if row.status == RunEntity.Status.READY]
        cache.store(job, job_version, {keys[row.pk]: row.output for row in succeeded})

    finished = _finish(lock_connection, batch, misses, save_and_cache)
    ready.extend(row for row in finished if row.status == RunEntity.Status.READY)


def reap_stale_claims() -> int:
    """Put `processing` rows whose entity lock nobody holds back in the queue. Returns how many.

    Claims take the entity locks before they commit, so a `processing` row without a lock holder
    belongs to a worker that is gone. `attempts` keeps the lost claim; a row at
    HAWK_MAX_CLAIM_ATTEMPTS fails instead, so an entity that kills its worker does not loop. A row
    with a newer row of its job and entity is superseded instead.
    """
    processing = list(
        RunEntity.objects.filter(status=RunEntity.Status.PROCESSING).values_list(
            "pk", "claim_id", "entity_type", "entity_id"
        ),
    )
    if not processing:
        return 0
    held = locks.locked_key_pairs()
    stale = [
        (pk, claim_id)
        for pk, claim_id, entity_type, entity_id in processing
        if (EntityType(entity_type).lock_code, entity_id) not in held
    ]
    requeued = failed = superseded = 0
    for pk, claim_id in stale:
        lost_claim = RunEntity.objects.filter(pk=pk, status=RunEntity.Status.PROCESSING, claim_id=claim_id)
        superseded += supersede_older(lost_claim)
        failed += _fail_exhausted(lost_claim)
        requeued += lost_claim.update(status=RunEntity.Status.QUEUED, claimed_at=None, updated_at=timezone.now())
    if requeued:
        logger.warning("Requeued %s processing entities whose worker is gone", requeued)
    if failed:
        logger.warning("Failed %s processing entities whose worker is gone, at max attempts", failed)
    if superseded:
        logger.warning("Superseded %s processing entities whose worker is gone: a newer push replaces them", superseded)
    return requeued


def _fail_exhausted(rows: QuerySet[RunEntity]) -> int:
    """Fail the `rows` claimed HAWK_MAX_CLAIM_ATTEMPTS times or more. Returns how many."""
    return rows.filter(attempts__gte=settings.HAWK_MAX_CLAIM_ATTEMPTS).update(
        status=RunEntity.Status.FAILED,
        failure_reason=Concat(
            Value("Exceeded max attempts (worker died "),
            Cast("attempts", CharField()),
            Value(" times)"),
        ),
        updated_at=timezone.now(),
    )


def entity_lock_key(row: RunEntity) -> tuple[int, int]:
    return EntityType(row.entity_type).lock_code, row.entity_id


def running_batches() -> dict[str, int]:
    """Batches running per job name: the distinct claims of `processing` rows."""
    return dict(
        RunEntity.objects.filter(status=RunEntity.Status.PROCESSING)
        .values("job")
        .annotate(batches=Count("claim_id", distinct=True))
        .values_list("job", "batches"),
    )


def _open_jobs(jobs: Sequence[AnyJob]) -> list[AnyJob]:
    """Jobs running fewer batches than their concurrency."""
    running = running_batches()
    return [job for job in jobs if running.get(job.name, 0) < job.concurrency]


def _claimable(jobs: Sequence[AnyJob]) -> QuerySet[RunEntity]:
    processing_same_entity = RunEntity.objects.filter(
        status=RunEntity.Status.PROCESSING,
        entity_type=OuterRef("entity_type"),
        entity_id=OuterRef("entity_id"),
    )
    return (
        RunEntity.objects.filter(status=RunEntity.Status.QUEUED, job__in=[job.name for job in jobs])
        .exclude(Exists(processing_same_entity))
        .order_by(Case(When(queue=JobQueue.PRIORITY, then=Value(0)), default=Value(1)), "created_at", "pk")
    )


_RESULT_FIELDS = ("status", "output", "job_version", "cache_hit", "failure_reason", "ready_at", "updated_at")


def _set(row: RunEntity, **fields: typing.Any) -> RunEntity:
    """Set the result `fields` on the row object, and `ready_at` when it becomes `ready`. Returns the row."""
    now = timezone.now()
    for name, value in fields.items():
        setattr(row, name, value)
    if row.status == RunEntity.Status.READY:
        row.ready_at = now
    row.updated_at = now
    return row


def _save(rows: list[RunEntity]) -> None:
    """Write the result fields `_set` put on `rows`, in one query."""
    RunEntity.objects.bulk_update(rows, _RESULT_FIELDS)


def _requeue(rows: list[RunEntity]) -> None:
    """Put `rows` back in the queue and take back the attempt of their claim; supersede those a newer push replaces."""
    owned = RunEntity.objects.filter(pk__in=[row.pk for row in rows])
    supersede_older(owned)
    owned.filter(status=RunEntity.Status.PROCESSING).update(
        status=RunEntity.Status.QUEUED,
        claimed_at=None,
        attempts=F("attempts") - 1,
        updated_at=timezone.now(),
    )


def _finish(
    lock_connection: locks.AdvisoryLockConnection,
    batch: ClaimedBatch,
    rows: list[RunEntity],
    write: Callable[[list[RunEntity]], None],
) -> list[RunEntity]:
    """Call `write` with the `rows` this worker still owns, in one transaction, then release the rows' entity locks.

    Owned: the row is still `processing` under this claim and the lock connection still holds the
    entity lock. Other rows are left as they are (the reaper or another worker has them). Returns
    the owned rows.
    """
    if not rows:
        return []
    with transaction.atomic():
        claimed = set(
            RunEntity.objects.select_for_update()
            .filter(pk__in=[row.pk for row in rows], status=RunEntity.Status.PROCESSING, claim_id=batch.claim_id)
            .values_list("pk", flat=True),
        )
        held = locks.locked_key_pairs(pid=lock_connection.pid) if claimed else set()
        owned = [row for row in rows if row.pk in claimed and entity_lock_key(row) in held]
        if owned:
            write(owned)
    if len(owned) < len(rows):
        logger.warning(
            "Results of %s %s entities not written: the claim was lost",
            len(rows) - len(owned),
            batch.job.name,
        )
    lock_connection.unlock_pairs(entity_lock_key(row) for row in rows)
    return owned
