import logging
import typing

from celery import shared_task
from celery.signals import worker_shutting_down
from django.conf import settings

from apps.helix.writer import HelixWriteError
from apps.runs import cache, drain, writeback

if typing.TYPE_CHECKING:
    from celery import Task

logger = logging.getLogger(__name__)


@worker_shutting_down.connect
def _stop_claiming(**_: object) -> None:
    """Sent in the worker's main process on SIGTERM (warm shutdown) and on cold shutdown."""
    drain.request_shutdown()


@shared_task
def drain_queue() -> None:
    """Process one batch. While claimable work remains, enqueue another drain after the claim and after the batch.

    The drain after the claim fills the other free concurrency slots; the one after the batch
    takes the slot this one frees. One batch per task keeps each run well under the Celery soft
    time limit. Pushes enqueue it (apps.runs.queue.nudge_drain) and beat sends it every 30 s.
    """
    if drain.drain_once(on_claimed=_enqueue_if_claimable):
        _enqueue_if_claimable()


def _enqueue_if_claimable() -> None:
    from apps.runs.queue import nudge_drain  # noqa: PLC0415  # queue imports this module

    if not drain.shutdown_requested() and drain.has_claimable_work():
        nudge_drain()


@shared_task
def reap_stale_claims() -> int:
    """Requeue `processing` entities whose worker is gone. Beat runs it every minute."""
    return drain.reap_stale_claims()


@shared_task
def purge_expired_cache() -> int:
    """Delete expired job result cache entries. Beat runs it daily."""
    deleted = cache.purge_expired()
    logger.info("Purged %s expired job result cache entries", deleted)
    return deleted


@shared_task
def flush_writebacks() -> None:
    """Write ready entities to Helix, priority first. Beat runs it every HAWK_WRITEBACK_INTERVAL_MINUTES."""
    writeback.flush()


PRIORITY_RETRY_BASE_SECONDS = 30
"""Delay before the first retry of a priority write; it doubles with each retry."""


@shared_task(bind=True, max_retries=None)
def write_priority(self: Task[..., None], run_entity_ids: list[int]) -> None:
    """Write ready priority entities to Helix (apps.runs.writeback.on_priority_ready enqueues it).

    A write that stops on a Helix refusal after writing at least one chunk enqueues a fresh task
    for the entities still `ready`, PRIORITY_RETRY_BASE_SECONDS later, so progress never uses up
    the retries. A held write lock, a busy Helix, a too-large refusal or a write error before any
    chunk is written retries with exponential backoff. After HAWK_WRITEBACK_MAX_ATTEMPTS tries the
    task stops and leaves the entities still `ready` to the next flush. Only write errors count
    against the entities (apps.runs.writeback).
    """
    try:
        writeback.write_priority(run_entity_ids)
    except writeback.PriorityWriteStoppedError as exc:
        logger.info("Priority write-back stopped after progress: %s; %s entities left", exc, len(exc.remaining))
        if exc.remaining:
            write_priority.apply_async(args=(exc.remaining,), countdown=PRIORITY_RETRY_BASE_SECONDS)
    except (writeback.WriteLockHeldError, HelixWriteError) as exc:
        attempt = self.request.retries + 1
        if attempt >= settings.HAWK_WRITEBACK_MAX_ATTEMPTS:
            reason = str(exc) or "another write-back holds the lock"
            logger.info("Priority write-back left to the next flush after %s tries: %s", attempt, reason)
            return
        raise self.retry(countdown=PRIORITY_RETRY_BASE_SECONDS * 2**self.request.retries) from exc
