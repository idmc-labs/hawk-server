import datetime as dt
import typing

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.runs.models import Run, RunEntity

TERMINAL_STATUSES = (RunEntity.Status.SENT, RunEntity.Status.FAILED, RunEntity.Status.SUPERSEDED)
CHUNK_SIZE = 500


class Command(BaseCommand):
    help = (
        "Delete runs older than --older-than-days whose entities are all sent, failed or superseded, "
        "with their entities. Request counts and the job result cache are kept."
    )

    @typing.override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--older-than-days", type=int, required=True)
        parser.add_argument("--dry-run", action="store_true", help="Count what would be deleted; delete nothing")

    @typing.override
    def handle(self, *args: typing.Any, **options: typing.Any) -> None:
        days: int = options["older_than_days"]
        unfinished = RunEntity.objects.filter(run=OuterRef("pk")).exclude(status__in=TERMINAL_STATUSES)
        runs = Run.objects.filter(created_at__lt=timezone.now() - dt.timedelta(days=days)).exclude(Exists(unfinished))
        run_ids = list(runs.values_list("pk", flat=True))
        if options["dry_run"]:
            entities = RunEntity.objects.filter(run_id__in=run_ids).count()
            self.stdout.write(f"Would delete {len(run_ids)} runs and {entities} entities older than {days} days.")
            return
        deleted_runs = deleted_entities = 0
        for start in range(0, len(run_ids), CHUNK_SIZE):
            chunk = run_ids[start : start + CHUNK_SIZE]
            with transaction.atomic():
                deleted_entities += RunEntity.objects.filter(run_id__in=chunk).delete()[0]
                deleted_runs += Run.objects.filter(pk__in=chunk).delete()[0]
        self.stdout.write(f"Deleted {deleted_runs} runs and {deleted_entities} entities older than {days} days.")
