"""Staff pages: runs, one run's entities, and the queue status. Staff log in through the Django admin."""

import datetime as dt
import typing
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count, Exists, IntegerField, Min, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from apps.api_clients.models import ApiClient
from apps.jobs.base import JobQueue
from apps.jobs.registry import JOBS
from apps.runs import drain, writeback
from apps.runs.models import EntityRequestCount, JobResultCache, Run, RunEntity

if typing.TYPE_CHECKING:
    import uuid

    from django.db.models import Model, QuerySet
    from django.http import HttpRequest, HttpResponse

RUNS_PER_PAGE = 50
ENTITIES_PER_PAGE = 100
STATUSES = RunEntity.Status.values
STORAGE_MODELS: tuple[type[Model], ...] = (Run, RunEntity, JobResultCache, EntityRequestCount, ApiClient)


class HelixIdForm(forms.Form):
    helix_id = forms.IntegerField(label="Helix id", required=False, min_value=1, max_value=2**31 - 1)


class RunSearchForm(HelixIdForm):
    job = forms.ChoiceField(
        label="Job",
        required=False,
        choices=[("", "Any job"), *((job.name, job.name) for job in JOBS)],
    )


def _filters(form: forms.Form) -> tuple[dict[str, typing.Any], list[str]]:
    """The valid, non-empty filters of a bound `form`, and one message per invalid field, which is ignored."""
    form.is_valid()
    filters = {name: value for name, value in form.cleaned_data.items() if value not in (None, "")}
    notices = [
        f"{form.fields[name].label}: {' '.join(str(error) for error in errors)} The filter is ignored."
        for name, errors in form.errors.items()
    ]
    return filters, notices


def _status_counts(prefix: str = "") -> dict[str, Count]:
    """One `Count` annotation per status, named after it, over the rows `prefix` (a relation path) leads to."""
    field = f"{prefix}pk" if prefix else "pk"
    return {status: Count(field, filter=Q(**{f"{prefix}status": status})) for status in STATUSES}


def _counts_by_status(run_entities: QuerySet[RunEntity]) -> dict[str, int]:
    return dict(run_entities.values("status").annotate(count=Count("pk")).values_list("status", "count"))


@staff_member_required
def run_list(request: HttpRequest) -> HttpResponse:
    """Runs, newest first. `job` keeps that job's runs, `helix_id` the runs with that entity id, of any entity type."""
    form = RunSearchForm(request.GET)
    filters, notices = _filters(form)
    runs = Run.objects.select_related("api_client").annotate(**_status_counts("entities__")).order_by("-created_at", "-pk")
    if "job" in filters:
        runs = runs.filter(job=filters["job"])
    if "helix_id" in filters:
        runs = runs.filter(Exists(RunEntity.objects.filter(run=OuterRef("pk"), entity_id=filters["helix_id"])))
    page = Paginator(runs, RUNS_PER_PAGE).get_page(request.GET.get("page"))
    rows = [(run, [(status, getattr(run, status)) for status in STATUSES]) for run in page]
    return render(
        request,
        "runs/run_list.html",
        {
            "form": form,
            "notices": notices,
            "filtered": bool(filters),
            "entity_query": urlencode({"helix_id": filters["helix_id"]}) if "helix_id" in filters else "",
            "page_query": urlencode(filters),
            "page": page,
            "rows": rows,
            "statuses": STATUSES,
        },
    )


@staff_member_required
def run_detail(request: HttpRequest, public_id: uuid.UUID) -> HttpResponse:
    """One run's entities. `status` keeps the entities in that status, `helix_id` the entity with that id."""
    run = get_object_or_404(Run.objects.select_related("api_client"), public_id=public_id)
    filters, notices = _filters(HelixIdForm(request.GET))
    run_entities = RunEntity.objects.filter(run=run)
    run_counts = _counts_by_status(run_entities)
    if "helix_id" in filters:
        run_entities = run_entities.filter(entity_id=filters["helix_id"])
    counts = _counts_by_status(run_entities) if filters else run_counts
    status = request.GET.get("status", "")
    entities = (
        run_entities.select_related("superseded_by__run")
        .annotate(
            request_count=Subquery(
                EntityRequestCount.objects.filter(
                    entity_type=OuterRef("entity_type"),
                    entity_id=OuterRef("entity_id"),
                ).values("count")[:1],
                output_field=IntegerField(),
            ),
        )
        .order_by("entity_id", "pk")
    )
    if status in STATUSES:
        entities = entities.filter(status=status)
    else:
        status = ""
    page = Paginator(entities, ENTITIES_PER_PAGE).get_page(request.GET.get("page"))
    return render(
        request,
        "runs/run_detail.html",
        {
            "run": run,
            "notices": notices,
            "helix_id": filters.get("helix_id"),
            "all_query": urlencode(filters),
            "run_counts": [(name, run_counts.get(name, 0)) for name in STATUSES],
            "counts": [(name, counts.get(name, 0), urlencode({**filters, "status": name})) for name in STATUSES],
            "status": status,
            "page_query": urlencode({**filters, "status": status} if status else filters),
            "page": page,
        },
    )


@staff_member_required
def queue_status(request: HttpRequest) -> HttpResponse:
    by_queue: dict[str, dict[str, int]] = {queue: dict.fromkeys(STATUSES, 0) for queue in JobQueue.values}
    by_job: dict[str, dict[str, int]] = {job.name: dict.fromkeys(STATUSES, 0) for job in JOBS}
    rows = RunEntity.objects.values("queue", "job", "status").annotate(count=Count("pk"))
    for queue, job, status, count in rows.values_list("queue", "job", "status", "count"):
        by_queue[queue][status] += count
        if job in by_job:
            by_job[job][status] += count
    running_batches = drain.running_batches()
    limit = settings.HAWK_BACKGROUND_QUEUE_LIMIT
    background_queued = by_queue[JobQueue.BACKGROUND][RunEntity.Status.QUEUED]
    oldest_ready_at = RunEntity.objects.filter(status=RunEntity.Status.READY).aggregate(oldest=Min("ready_at"))["oldest"]
    return render(
        request,
        "runs/status.html",
        {
            "statuses": STATUSES,
            "queues": [(JobQueue(queue).label, list(counts.items())) for queue, counts in by_queue.items()],
            "background": {
                "queued": background_queued,
                "limit": limit,
                "percent": min(100, round(100 * background_queued / limit)) if limit else 100,
            },
            "jobs": [
                {
                    "name": job.name,
                    "queued": by_job[job.name][RunEntity.Status.QUEUED],
                    "processing": by_job[job.name][RunEntity.Status.PROCESSING],
                    "ready": by_job[job.name][RunEntity.Status.READY],
                    "running_batches": running_batches.get(job.name, 0),
                    "concurrency": job.concurrency,
                    "version": job.version,
                }
                for job in JOBS
            ],
            "tables": _table_sizes(),
            "database_size": _database_size(),
            "oldest_ready_at": oldest_ready_at,
            "ready_overdue": oldest_ready_at is not None
            and timezone.now() - oldest_ready_at > dt.timedelta(hours=settings.HAWK_READY_MAX_AGE_HOURS),
            "ready_max_age_hours": settings.HAWK_READY_MAX_AGE_HOURS,
            "last_flush": writeback.last_flush(),
            "size_cap": writeback.size_cap(),
            "configured_max_bytes": settings.HAWK_WRITEBACK_MAX_BYTES,
        },
    )


def _table_sizes() -> list[dict[str, typing.Any]]:
    """Name, total size (with indexes and TOAST) and estimated row count of each table on the page."""
    tables = [model._meta.db_table for model in STORAGE_MODELS]
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT relname, pg_total_relation_size(oid), GREATEST(reltuples, 0)::bigint
            FROM pg_class WHERE relkind = 'r' AND relname = ANY(%s) AND pg_table_is_visible(oid)
            """,
            [tables],
        )
        sizes = {name: (size, rows) for name, size, rows in cursor.fetchall()}
    return [{"name": name, "size": sizes.get(name, (0, 0))[0], "rows": sizes.get(name, (0, 0))[1]} for name in tables]


def _database_size() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_database_size(current_database())")
        row = cursor.fetchone()
    return row[0] if row else 0
