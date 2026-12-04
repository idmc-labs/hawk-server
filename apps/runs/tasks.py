import logging

from celery import shared_task
from celery.signals import worker_shutting_down

from apps.runs import cache, drain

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
