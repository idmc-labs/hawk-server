import logging

from celery import shared_task

from apps.notes.models import Note

logger = logging.getLogger(__name__)


@shared_task
def count_notes() -> int:
    """Log and return the number of notes. Beat runs it every minute (CELERY_BEAT_SCHEDULE)."""
    count = Note.objects.count()
    logger.info("Notes: %d", count)
    return count
