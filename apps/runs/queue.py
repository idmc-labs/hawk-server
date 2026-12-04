"""Hand-off from accepted pushes to the queue workers."""

import logging

from apps.runs.tasks import drain_queue

logger = logging.getLogger(__name__)

NUDGE_EXPIRES_SECONDS = 120
"""A nudge no worker starts within this time is discarded, so paused `jobs` workers find no backlog of nudges."""


def nudge_drain() -> None:
    """Enqueue a drain on the `jobs` Celery queue: after a push commits, and from a drain that leaves work.

    A nudge that cannot be sent is logged and dropped; beat sends a drain every 30 s.
    """
    try:
        drain_queue.apply_async(expires=NUDGE_EXPIRES_SECONDS)
    except Exception:
        logger.warning("Could not enqueue a queue drain; the beat backstop picks the push up", exc_info=True)
