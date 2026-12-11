"""Write-back of ready results to Helix, as bulk edits (apps.helix.writer).

Priority rows are written as soon as they are ready (`on_priority_ready`, then the
`write_priority` task, which retries). `flush`, which beat runs every
HAWK_WRITEBACK_INTERVAL_MINUTES, writes the ready priority rows first (those whose write task was
lost or gave up), then the ready background rows. Every Helix write runs while this process holds
the session advisory lock WRITEBACK_LOCK_KEY, so one Hawk deployment has at most one write in
flight. Rows are read, and fail, only while the lock is held, so nothing changes a row while its
write is in flight.

The latest push of an entity wins: a write sends only the newest ready row of each job and
entity, and never a row older than one already sent; such older rows become `superseded`.

Helix runs one HULK import at a time, and Hawk's own previous import keeps it busy, so a busy
Helix is normal: its rows stay `ready` for the next try and it never counts against them. A
Helix write error counts against each priority row of the write (`write_attempts`); a row fails
at HAWK_WRITEBACK_MAX_ATTEMPTS errors. Any row still `ready` after HAWK_READY_MAX_AGE_HOURS fails.

Each write holds at most HAWK_WRITEBACK_MAX_ENTITIES rows and the size cap in bytes of bulk-edit
file. The size cap is HAWK_WRITEBACK_MAX_BYTES, or a lower cap learned from Helix: when Helix (its
HULK_BULK_EDIT_MAX_BYTES) or a proxy in front of it (HTTP 413) refuses a write of several rows as
too large, the cap becomes half that write's file for LEARNED_MAX_BYTES_TTL, and the flush or
priority write stops with the rows `ready`. A row whose own line is over HAWK_WRITEBACK_MAX_BYTES
fails without being sent; a row whose line is over a learned cap only is written alone. A write of
a single row Helix refuses as too large fails that row. A too-large refusal is neither busy nor a
write error. Rows that fail as too large in one flush or priority write make one error event.

Each chunk is read after the previous write, so it holds the rows that are newest at that time.
When a flush or priority write sends a job's rows in more than one chunk, each chunk's bulk-edit
name ends in `:<n>`, its number from 1.

A written row becomes `sent` with the HulkBulkImport id. Hawk does not poll the import; Helix
checks each entity's preconditions and skips the stale ones.
"""

import collections
import dataclasses
import datetime as dt
import logging
import typing

from django.conf import settings
from django.core.cache import cache
from django.db.models import Exists, F, Min, Q
from django.utils import timezone

from apps.helix.writer import HelixBusyError, HelixTooLargeError, HelixWriteError, WriteEntity, encode_line, get_writer
from apps.jobs.base import JobQueue
from apps.runs import locks
from apps.runs.models import RunEntity, newer_rows, supersede_older

if typing.TYPE_CHECKING:
    from django.db.models import QuerySet

logger = logging.getLogger(__name__)

LAST_FLUSH_CACHE_KEY = "runs:writeback:last-flush"
LEARNED_MAX_BYTES_CACHE_KEY = "runs:writeback:learned-max-bytes"
LEARNED_MAX_BYTES_TTL = dt.timedelta(hours=24)
"""How long a size cap learned from a Helix refusal lasts."""
READ_BATCH_SIZE = 100
"""Most rows one query reads while a chunk is built."""


class LastFlush(typing.TypedDict):
    at: dt.datetime
    outcome: str
    written: int
    failed_too_large: int


class SizeCap(typing.TypedDict):
    max_bytes: int
    learned: bool


class WriteLockHeldError(Exception):
    """Another write-back holds WRITEBACK_LOCK_KEY."""


class PriorityWriteStoppedError(Exception):
    """A priority write stopped on a Helix error after it wrote at least one chunk.

    `remaining` holds those of its row ids that are still `ready`.
    """

    def __init__(self, written: int, remaining: list[int], error: HelixWriteError) -> None:
        super().__init__(f"wrote {written} entities, then: {error}")
        self.written = written
        self.remaining = remaining


def on_priority_ready(run_entity_ids: list[int]) -> None:
    """Called after priority RunEntity rows (`run_entity_ids`, primary keys) become `ready` and commit.

    Enqueues their write on the `default` Celery queue. A write that cannot be enqueued leaves the
    rows `ready` for the next flush.
    """
    from apps.runs.tasks import write_priority  # noqa: PLC0415  # tasks imports drain, which imports this module

    try:
        write_priority.delay(run_entity_ids)
    except Exception:
        logger.exception("Could not enqueue the write-back of %s priority entities", len(run_entity_ids))


def flush() -> LastFlush:
    """Fail rows ready too long, then write ready priority rows, then ready background rows; record the outcome.

    Each write is one job's oldest ready rows of one queue, within the size caps. Rows that fail
    as too large do not stop the flush, and the recorded outcome counts them. The flush stops at
    the first write Helix refuses as busy (deferred), as too large (deferred, with a lower size
    cap) or with an error; the rows not written stay `ready` for the next flush. Nothing is
    written while another write-back holds the lock.
    """
    now = timezone.now()
    writes = _Writes(now)
    with locks.AdvisoryLockConnection() as lock_connection:
        if not lock_connection.try_lock(locks.WRITEBACK_LOCK_KEY):
            return _record_flush(now, "skipped: another write-back holds the lock", writes)
        fail_expired(now)
        try:
            for queue in (JobQueue.PRIORITY, JobQueue.BACKGROUND):
                _flush_queue(queue, writes)
        except HelixBusyError:
            logger.info("Write-back deferred: Helix is busy with another import")
            outcome = "deferred: helix busy"
        except HelixTooLargeError:
            outcome = f"deferred: helix refused size, cap lowered to {size_cap()['max_bytes']} bytes"
        except HelixWriteError as exc:
            logger.error("Write-back stopped: %s", exc)
            outcome = f"error: {exc}"
        else:
            outcome = "ok" if writes.written else "nothing to write"
        finally:
            writes.log_failures()
    return _record_flush(now, outcome, writes)


def write_priority(run_entity_ids: list[int]) -> int:
    """Write the rows of `run_entity_ids` that are still `ready` and newest, by job, within the size caps. Returns how many.

    Raises WriteLockHeldError while another write-back holds the lock. A Helix refusal raises
    HelixBusyError (busy), HelixTooLargeError (too large; the size cap is lowered) or
    HelixWriteError (any other error), or PriorityWriteStoppedError instead once a chunk was
    written. Rows not written stay `ready`, except those a write error takes to
    HAWK_WRITEBACK_MAX_ATTEMPTS and those too large to write, which fail.
    """
    writes = _Writes(timezone.now())
    with locks.AdvisoryLockConnection() as lock_connection:
        if not lock_connection.try_lock(locks.WRITEBACK_LOCK_KEY):
            raise WriteLockHeldError
        try:
            for job, label in _priority_labels(run_entity_ids).items():
                while (chunk := _next_chunk(_sendable().filter(pk__in=run_entity_ids, job=job), writes)) is not None:
                    _write(job, label, chunk, writes)
        except HelixWriteError as exc:
            if not writes.written:
                raise
            ready = set(
                RunEntity.objects.filter(pk__in=run_entity_ids, status=RunEntity.Status.READY).values_list("pk", flat=True)
            )
            raise PriorityWriteStoppedError(writes.written, [pk for pk in run_entity_ids if pk in ready], exc) from exc
        finally:
            writes.log_failures()
    return writes.written


def fail_expired(now: dt.datetime) -> int:
    """Fail rows `ready` for more than HAWK_READY_MAX_AGE_HOURS, with one error event for all of them.

    Call it only while holding WRITEBACK_LOCK_KEY.
    """
    hours = settings.HAWK_READY_MAX_AGE_HOURS
    failed = RunEntity.objects.filter(
        status=RunEntity.Status.READY,
        ready_at__lt=now - dt.timedelta(hours=hours),
    ).update(
        status=RunEntity.Status.FAILED,
        failure_reason=f"Not written back to Helix within {hours} hours",
        updated_at=now,
    )
    if failed:
        logger.error("%s entities were ready for more than %s hours and failed", failed, hours)
    return failed


def last_flush() -> LastFlush | None:
    """Time, outcome, written and too-large row counts of the latest flush, if the cache still has it."""
    return cache.get(LAST_FLUSH_CACHE_KEY)


def size_cap() -> SizeCap:
    """The size cap of a write: the learned cap while it lasts and is below HAWK_WRITEBACK_MAX_BYTES, else that setting."""
    configured = settings.HAWK_WRITEBACK_MAX_BYTES
    learned = cache.get(LEARNED_MAX_BYTES_CACHE_KEY)
    if learned is not None and learned < configured:
        return {"max_bytes": learned, "learned": True}
    return {"max_bytes": configured, "learned": False}


def write_entity(row: RunEntity) -> WriteEntity:
    """The bulk-edit line of a ready row: job output plus the Hawk bookkeeping fields, and the pushed preconditions."""
    return {
        "id": row.entity_id,
        "fields": {**(row.output or {}), "hawk_processing_needed": False, "hawk_version": row.job_version},
        "preconditions": row.preconditions,
    }


def write_name(job: str, label: str, now: dt.datetime, number: int | None = None) -> str:
    """Name of a Helix bulk edit: `hawk:<job>:<flush or run uuid>:<UTC ISO time>`, then `:<number>` if given."""
    name = f"hawk:{job}:{label}:{now.astimezone(dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}"
    return name if number is None else f"{name}:{number}"


def _sendable() -> QuerySet[RunEntity]:
    """Ready rows without a newer ready or sent row of their job and entity. Older ready rows become `superseded` first.

    One query reads the rows, so it returns at most one row per job and entity, even while drains
    commit new ready rows.
    """
    ready = RunEntity.objects.filter(status=RunEntity.Status.READY)
    supersede_older(ready, RunEntity.Status.READY, RunEntity.Status.SENT)
    return ready.filter(~Exists(newer_rows(RunEntity.Status.READY, RunEntity.Status.SENT)))


@dataclasses.dataclass
class _Chunk:
    rows: list[RunEntity]
    size: int
    """Bytes of the bulk-edit file."""
    more: bool
    """Rows that did not fit in the chunk remain."""


class _Writes:
    """One flush or priority write: its time, the chunks it wrote per job, and its row counts."""

    def __init__(self, now: dt.datetime) -> None:
        self.now = now
        self.written = 0
        self.failed_too_large = 0
        self._chunks: collections.Counter[str] = collections.Counter()

    def name(self, job: str, label: str, chunk: _Chunk) -> str:
        """The bulk-edit name of the next chunk of `job`: numbered once the job has more than one chunk."""
        self._chunks[job] += 1
        number = self._chunks[job]
        return write_name(job, label, self.now, number if number > 1 or chunk.more else None)

    def fail_too_large(self, rows: list[RunEntity], reason: str) -> None:
        self.failed_too_large += _fail(rows, reason, self.now)

    def log_failures(self) -> None:
        if self.failed_too_large:
            logger.error("%s entities failed: too large to write back to Helix", self.failed_too_large)


def _flush_queue(queue: JobQueue, writes: _Writes) -> None:
    """Write the sendable rows of `queue` in chunks of one job: always the job with the oldest ready row next."""
    while True:
        ready = _sendable().filter(queue=queue)
        oldest = ready.values("job").annotate(oldest=Min("ready_at")).order_by("oldest", "job").first()
        if oldest is None:
            return
        job = oldest["job"]
        chunk = _next_chunk(ready.filter(job=job), writes)
        if chunk is None:
            return
        _write(job, "flush", chunk, writes)


def _priority_labels(run_entity_ids: list[int]) -> dict[str, str]:
    """The jobs of the sendable rows of `run_entity_ids`, oldest ready row first, each with its bulk-edit label.

    The label is the run's uuid when the job's rows are of one run, else `priority`.
    """
    runs: dict[str, set[str]] = {}
    rows = _sendable().filter(pk__in=run_entity_ids).order_by("ready_at", "pk").values_list("job", "run__public_id")
    for job, run_id in rows:
        runs.setdefault(job, set()).add(str(run_id))
    return {job: run_ids.pop() if len(run_ids) == 1 else "priority" for job, run_ids in runs.items()}


def _next_chunk(sendable: QuerySet[RunEntity], writes: _Writes) -> _Chunk | None:
    """The oldest rows of `sendable` (rows of one job) that fit in one write, or None when it has no row.

    Reads READ_BATCH_SIZE rows at a time until the chunk is full. A row whose own line is over
    HAWK_WRITEBACK_MAX_BYTES fails as it is reached, and is in no chunk; a row whose line is over
    the size cap only is alone in its chunk. A last query keeps the rows still in `sendable`, so
    the chunk holds at most one row per entity, its newest, even while drains commit new rows.
    """
    max_bytes = settings.HAWK_WRITEBACK_MAX_BYTES
    cap = size_cap()["max_bytes"]
    max_entities = settings.HAWK_WRITEBACK_MAX_ENTITIES
    ordered = sendable.order_by("ready_at", "pk")
    rows: list[RunEntity] = []
    size = 0
    read = False
    page = ordered
    while True:
        limit = min(READ_BATCH_SIZE, max_entities - len(rows) + 1)
        batch = list(page[:limit])
        read = read or bool(batch)
        for row in batch:
            line_size = len(encode_line(write_entity(row)))
            if line_size > max_bytes:
                writes.fail_too_large(
                    [row],
                    f"Bulk-edit line is {line_size} bytes, over HAWK_WRITEBACK_MAX_BYTES ({max_bytes})",
                )
                continue
            if rows and (size + line_size > cap or len(rows) >= max_entities):
                return _checked_chunk(sendable, rows, more=True)
            rows.append(row)
            size += line_size
        if len(batch) < limit:
            break
        last = batch[-1]
        page = ordered.filter(Q(ready_at__gt=last.ready_at) | Q(ready_at=last.ready_at, pk__gt=last.pk))
    if not read:
        return None
    return _checked_chunk(sendable, rows, more=False)


def _checked_chunk(sendable: QuerySet[RunEntity], rows: list[RunEntity], *, more: bool) -> _Chunk:
    """A chunk of those of `rows` still in `sendable`."""
    still = set(sendable.filter(pk__in=[row.pk for row in rows]).values_list("pk", flat=True)) if rows else set()
    kept = [row for row in rows if row.pk in still]
    return _Chunk(rows=kept, size=sum(len(encode_line(write_entity(row))) for row in kept), more=more)


def _write(job: str, label: str, chunk: _Chunk, writes: _Writes) -> None:
    """Write the rows of `chunk` of `job` as one bulk edit and mark them `sent`.

    A job's name is its Helix trigger action (Job.trigger_action). When Helix refuses a chunk of
    several rows as too large, the size cap becomes half its file before the error is raised; a
    single row it refuses as too large fails. A write error other than a busy Helix or a
    too-large refusal counts against the priority rows, and fails those at
    HAWK_WRITEBACK_MAX_ATTEMPTS, before it is raised.
    """
    if not chunk.rows:
        return
    rows = chunk.rows
    now = writes.now
    try:
        bulk_import_id = get_writer().write(job, writes.name(job, label, chunk), [write_entity(row) for row in rows])
    except HelixTooLargeError as exc:
        if len(rows) == 1:
            writes.fail_too_large(rows, f"Helix refused the row as too large: {exc}")
            return
        cap = _lower_size_cap(chunk.size)
        logger.warning(
            "Helix refused a write of %s %s entities (%s bytes) as too large; size cap lowered to %s bytes: %s",
            len(rows),
            job,
            chunk.size,
            cap,
            exc,
        )
        raise
    except HelixBusyError:
        raise
    except HelixWriteError as exc:
        _count_write_error(rows, exc, now)
        raise
    writes.written += RunEntity.objects.filter(pk__in=[row.pk for row in rows], status=RunEntity.Status.READY).update(
        status=RunEntity.Status.SENT,
        bulk_import_id=bulk_import_id,
        sent_at=now,
        updated_at=now,
    )
    logger.info("Wrote %s %s entities to Helix (bulk import %s)", len(rows), job, bulk_import_id)


def _lower_size_cap(refused_bytes: int) -> int:
    """Learn a size cap of half `refused_bytes` (at least 1) for LEARNED_MAX_BYTES_TTL. Returns it."""
    cap = max(1, refused_bytes // 2)
    cache.set(LEARNED_MAX_BYTES_CACHE_KEY, cap, timeout=LEARNED_MAX_BYTES_TTL.total_seconds())
    return cap


def _fail(rows: list[RunEntity], reason: str, now: dt.datetime) -> int:
    """Fail those of `rows` still `ready` with `reason`. Returns how many."""
    return RunEntity.objects.filter(pk__in=[row.pk for row in rows], status=RunEntity.Status.READY).update(
        status=RunEntity.Status.FAILED,
        failure_reason=reason,
        updated_at=now,
    )


def _count_write_error(rows: list[RunEntity], error: HelixWriteError, now: dt.datetime) -> None:
    max_attempts = settings.HAWK_WRITEBACK_MAX_ATTEMPTS
    priority = RunEntity.objects.filter(
        pk__in=[row.pk for row in rows],
        status=RunEntity.Status.READY,
        queue=JobQueue.PRIORITY,
    )
    priority.update(write_attempts=F("write_attempts") + 1, updated_at=now)
    failed = priority.filter(write_attempts__gte=max_attempts).update(
        status=RunEntity.Status.FAILED,
        failure_reason=f"Write-back failed after {max_attempts} attempts: {error}",
        updated_at=now,
    )
    if failed:
        logger.error("Write-back of %s priority entities failed after %s attempts: %s", failed, max_attempts, error)


def _record_flush(now: dt.datetime, outcome: str, writes: _Writes) -> LastFlush:
    failed = writes.failed_too_large
    if failed:
        outcome = (
            f"partial: {failed} failed as too large"
            if outcome in ("ok", "nothing to write")
            else f"{outcome}; {failed} failed as too large"
        )
    record: LastFlush = {"at": now, "outcome": outcome, "written": writes.written, "failed_too_large": failed}
    cache.set(LAST_FLUSH_CACHE_KEY, record, timeout=None)
    return record
