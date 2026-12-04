"""Write-back of ready results to Helix, as bulk edits (apps.helix.writer).

Background rows wait for `flush_background`, which beat runs every HAWK_WRITEBACK_INTERVAL_MINUTES.
Priority rows are written as soon as they are ready (`on_priority_ready`, then the
`write_priority` task, which retries). Every Helix write runs while this process holds the session
advisory lock WRITEBACK_LOCK_KEY, so one Hawk deployment has at most one write in flight: Helix
runs one HULK import at a time.

A written row becomes `sent` with the HulkBulkImport id. Hawk does not poll the import; Helix
checks each entity's preconditions and skips the stale ones.
"""

import datetime as dt
import logging
import typing

from django.conf import settings
from django.core.cache import cache
from django.db.models import Min
from django.utils import timezone

from apps.helix.writer import HelixBusyError, HelixWriteError, WriteEntity, get_writer
from apps.jobs.base import JobQueue
from apps.runs import locks
from apps.runs.models import RunEntity

if typing.TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

LAST_FLUSH_CACHE_KEY = "runs:writeback:last-flush"


class LastFlush(typing.TypedDict):
    at: dt.datetime
    outcome: str
    written: int


class WriteLockHeldError(Exception):
    """Another write-back holds WRITEBACK_LOCK_KEY."""


def on_priority_ready(run_entity_ids: list[int]) -> None:
    """Called after priority RunEntity rows (`run_entity_ids`, primary keys) become `ready` and commit.

    Enqueues their write on the `default` Celery queue. A write that cannot be enqueued leaves the
    rows `ready`; they fail after HAWK_READY_MAX_AGE_HOURS.
    """
    from apps.runs.tasks import write_priority  # noqa: PLC0415  # tasks imports drain, which imports this module

    try:
        write_priority.delay(run_entity_ids)
    except Exception:
        logger.exception("Could not enqueue the write-back of %s priority entities", len(run_entity_ids))


def flush_background() -> LastFlush:
    """Fail rows ready too long, then write ready background rows, oldest first, and record the outcome.

    Each write is one job's oldest HAWK_WRITEBACK_MAX_ENTITIES ready rows. The flush stops at the
    first write Helix refuses (busy or error); its rows stay `ready` for the next flush. Nothing is
    written while another write-back holds the lock.
    """
    now = timezone.now()
    fail_expired(now)
    written = 0
    with locks.AdvisoryLockConnection() as lock_connection:
        if not lock_connection.try_lock(locks.WRITEBACK_LOCK_KEY):
            return _record_flush(now, "skipped: another write-back holds the lock", written)
        try:
            for job, rows in _background_chunks():
                written += _write(job, "flush", rows, now)
        except HelixBusyError as exc:
            logger.warning("Background write-back stopped: Helix is busy (%s)", exc)
            return _record_flush(now, f"helix busy: {exc}", written)
        except HelixWriteError as exc:
            logger.error("Background write-back stopped: %s", exc)
            return _record_flush(now, f"error: {exc}", written)
    return _record_flush(now, "ok" if written else "nothing to write", written)


def write_priority(run_entity_ids: list[int]) -> int:
    """Write the rows of `run_entity_ids` that are still `ready`, one bulk edit per job. Returns how many.

    Raises WriteLockHeldError while another write-back holds the lock, and HelixBusyError or
    HelixWriteError when Helix refuses a write; rows not written stay `ready`.
    """
    now = timezone.now()
    rows = list(
        RunEntity.objects.filter(pk__in=run_entity_ids, status=RunEntity.Status.READY)
        .select_related("run")
        .order_by("ready_at", "pk"),
    )
    if not rows:
        return 0
    written = 0
    with locks.AdvisoryLockConnection() as lock_connection:
        if not lock_connection.try_lock(locks.WRITEBACK_LOCK_KEY):
            raise WriteLockHeldError
        for job in dict.fromkeys(row.job for row in rows):
            job_rows = [row for row in rows if row.job == job]
            run_ids = {row.run.public_id for row in job_rows}
            label = str(run_ids.pop()) if len(run_ids) == 1 else "priority"
            written += _write(job, label, job_rows, now)
    return written


def fail_priority(run_entity_ids: list[int], reason: str) -> int:
    """Fail the rows of `run_entity_ids` that are still `ready`. Returns how many."""
    return RunEntity.objects.filter(pk__in=run_entity_ids, status=RunEntity.Status.READY).update(
        status=RunEntity.Status.FAILED,
        failure_reason=reason,
        updated_at=timezone.now(),
    )


def fail_expired(now: dt.datetime) -> int:
    """Fail rows `ready` for more than HAWK_READY_MAX_AGE_HOURS, with one error event for all of them."""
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
    """Time, outcome and written row count of the latest background flush, if the cache still has it."""
    return cache.get(LAST_FLUSH_CACHE_KEY)


def write_entity(row: RunEntity) -> WriteEntity:
    """The bulk-edit line of a ready row: job output plus the Hawk bookkeeping fields, and the pushed preconditions."""
    return {
        "id": row.entity_id,
        "fields": {**(row.output or {}), "hawk_processing_needed": False, "hawk_version": row.job_version},
        "preconditions": row.preconditions,
    }


def write_name(job: str, label: str, now: dt.datetime) -> str:
    """Name of a Helix bulk edit: `hawk:<job>:<flush or run uuid>:<UTC ISO time>`."""
    return f"hawk:{job}:{label}:{now.astimezone(dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}"


def _background_chunks() -> Iterator[tuple[str, list[RunEntity]]]:
    """Chunks of ready background rows, each of one job: always the job with the oldest ready row next."""
    ready = RunEntity.objects.filter(status=RunEntity.Status.READY, queue=JobQueue.BACKGROUND)
    while True:
        oldest = ready.values("job").annotate(oldest=Min("ready_at")).order_by("oldest", "job").first()
        if oldest is None:
            return
        job = oldest["job"]
        rows = list(ready.filter(job=job).order_by("ready_at", "pk")[: settings.HAWK_WRITEBACK_MAX_ENTITIES])
        yield job, rows


def _write(job: str, label: str, rows: list[RunEntity], now: dt.datetime) -> int:
    """Write `rows` of `job` as one bulk edit and mark them `sent`. Returns how many.

    A job's name is its Helix trigger action (Job.trigger_action).
    """
    bulk_import_id = get_writer().write(job, write_name(job, label, now), [write_entity(row) for row in rows])
    sent = RunEntity.objects.filter(pk__in=[row.pk for row in rows], status=RunEntity.Status.READY).update(
        status=RunEntity.Status.SENT,
        bulk_import_id=bulk_import_id,
        sent_at=now,
        updated_at=now,
    )
    logger.info("Wrote %s %s entities to Helix (bulk import %s)", len(rows), job, bulk_import_id)
    return sent


def _record_flush(now: dt.datetime, outcome: str, written: int) -> LastFlush:
    record: LastFlush = {"at": now, "outcome": outcome, "written": written}
    cache.set(LAST_FLUSH_CACHE_KEY, record, timeout=None)
    return record
