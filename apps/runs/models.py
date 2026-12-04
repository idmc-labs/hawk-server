import typing
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Exists, OuterRef, QuerySet, Subquery
from django.utils import timezone

from apps.api_clients.models import ApiClient
from apps.jobs.base import EntityType, JobQueue


class Run(models.Model):
    """One accepted push: entities of one job, in one queue, from one API client."""

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    job = models.CharField(max_length=100)
    queue = models.CharField(max_length=20, choices=JobQueue.choices)
    api_client = models.ForeignKey(ApiClient, on_delete=models.PROTECT, related_name="runs")
    created_at = models.DateTimeField(auto_now_add=True)
    accepted = models.PositiveIntegerField()

    class Meta:
        ordering = ("-created_at",)

    @typing.override
    def __str__(self) -> str:
        return f"{self.job} {self.public_id}"

    @property
    def url(self) -> str:
        """Absolute URL of the run page, which Helix stores with the push."""
        return f"{settings.HAWK_PUBLIC_URL}/runs/{self.public_id}/"


class RunEntity(models.Model):
    """One entity of a run, and its place in the queue. Postgres is the queue of record."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        PROCESSING = "processing", "Processing"
        READY = "ready", "Ready"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        SUPERSEDED = "superseded", "Superseded"

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="entities")
    job = models.CharField(max_length=100)
    entity_type = models.CharField(max_length=30, choices=EntityType.choices)
    entity_id = models.IntegerField(help_text="Helix id (int4)")
    queue = models.CharField(max_length=20, choices=JobQueue.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    preconditions = models.JSONField()
    input = models.JSONField()
    output = models.JSONField(null=True, blank=True)
    job_version = models.PositiveIntegerField(null=True, blank=True)
    cache_hit = models.BooleanField(default=False)
    failure_reason = models.TextField(blank=True)
    bulk_import_id = models.IntegerField(null=True, blank=True, help_text="Helix HulkBulkImport id of the write-back")
    superseded_by = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    attempts = models.PositiveIntegerField(default=0, help_text="Times a worker claimed the entity")
    write_attempts = models.PositiveIntegerField(default=0, help_text="Helix write errors of a priority write-back")
    claim_id = models.UUIDField(null=True, blank=True, help_text="Batch of the claim while processing")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = (
            models.Index(fields=("status", "queue", "job", "created_at"), name="runentity_claim_idx"),
            models.Index(fields=("entity_type", "entity_id", "status"), name="runentity_dedupe_idx"),
        )

    @typing.override
    def __str__(self) -> str:
        return f"{self.job} {self.entity_type} {self.entity_id} ({self.status})"


def newer_rows(*statuses: str) -> QuerySet[RunEntity]:
    """Rows of the outer row's job and entity (OuterRef) pushed after it, in `statuses` (any if none), newest first.

    Pushes run one at a time (apps.runs.push), so a later push has higher primary keys.
    """
    rows = RunEntity.objects.filter(
        job=OuterRef("job"),
        entity_type=OuterRef("entity_type"),
        entity_id=OuterRef("entity_id"),
        pk__gt=OuterRef("pk"),
    )
    if statuses:
        rows = rows.filter(status__in=statuses)
    return rows.order_by("-pk")


def supersede_older(rows: QuerySet[RunEntity], *newer_statuses: str) -> int:
    """Mark `superseded` each of `rows` that has a newer row (see `newer_rows`), linked to the newest. Returns how many."""
    newer = newer_rows(*newer_statuses)
    return rows.filter(Exists(newer)).update(
        status=RunEntity.Status.SUPERSEDED,
        superseded_by=Subquery(newer.values("pk")[:1]),
        updated_at=timezone.now(),
    )


class EntityRequestCount(models.Model):
    """How many accepted pushes asked for one Helix entity. Never purged."""

    entity_type = models.CharField(max_length=30, choices=EntityType.choices)
    entity_id = models.IntegerField()
    count = models.PositiveIntegerField(default=0)
    last_requested_at = models.DateTimeField()

    class Meta:
        constraints = (
            models.UniqueConstraint(fields=("entity_type", "entity_id"), name="entityrequestcount_entity_unique"),
        )

    @typing.override
    def __str__(self) -> str:
        return f"{self.entity_type} {self.entity_id}: {self.count}"


class JobResultCache(models.Model):
    """Successful output of a job version for one cache key (apps.runs.cache)."""

    job = models.CharField(max_length=100)
    job_version = models.PositiveIntegerField()
    key_hash = models.CharField(max_length=64, help_text="sha256 of the canonical JSON of the input's cache key fields")
    output = models.JSONField()
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = (models.UniqueConstraint(fields=("job", "job_version", "key_hash"), name="jobresultcache_key_unique"),)

    @typing.override
    def __str__(self) -> str:
        return f"{self.job} v{self.job_version} {self.key_hash[:12]}"
