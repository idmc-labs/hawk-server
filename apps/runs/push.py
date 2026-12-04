"""Accept a push: queue its entities in one transaction, all or nothing."""

import typing

from django.conf import settings
from django.db import connection, transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from apps.jobs.base import JobQueue
from apps.runs import locks, queue
from apps.runs.models import EntityRequestCount, Run, RunEntity

if typing.TYPE_CHECKING:
    from apps.api_clients.models import ApiClient
    from apps.jobs.registry import AnyJob


class PushedEntity(typing.NamedTuple):
    id: int
    preconditions: dict[str, typing.Any]
    input: dict[str, typing.Any]


class BackgroundQueueFullError(Exception):
    def __init__(self, queued: int, pushed: int, limit: int) -> None:
        super().__init__(f"Background queue is full: {queued} queued, {pushed} pushed, limit {limit}.")


def push_entities(job: AnyJob, api_client: ApiClient, queue_name: JobQueue, entities: list[PushedEntity]) -> Run:
    """Queue `entities` for `job` as one Run.

    Queued rows of the same job and entity become `superseded`; rows already processing stay.
    A background push that would take the queue over HAWK_BACKGROUND_QUEUE_LIMIT raises
    BackgroundQueueFullError and writes nothing. Priority pushes are never refused.

    Pushes run one at a time (PUSH_LOCK_KEY, held until commit), so each push supersedes the rows
    of every earlier push, a later push has higher RunEntity primary keys, and two background
    pushes cannot both pass the capacity check.
    """
    entity_ids = sorted(entity.id for entity in entities)
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [locks.PUSH_LOCK_KEY])
        if queue_name == JobQueue.BACKGROUND:
            _check_background_capacity(job, entity_ids)
        run = Run.objects.create(job=job.name, queue=queue_name, api_client=api_client, accepted=len(entities))
        RunEntity.objects.bulk_create(
            RunEntity(
                run=run,
                job=job.name,
                entity_type=job.entity_type,
                entity_id=entity.id,
                queue=queue_name,
                preconditions=entity.preconditions,
                input=entity.input,
            )
            for entity in entities
        )
        _queued_rows(job, entity_ids).exclude(run=run).update(
            status=RunEntity.Status.SUPERSEDED,
            superseded_by=Subquery(RunEntity.objects.filter(run=run, entity_id=OuterRef("entity_id")).values("pk")[:1]),
        )
        _count_requests(job, entity_ids)
        transaction.on_commit(queue.nudge_drain)
    return run


def _queued_rows(job: AnyJob, entity_ids: list[int]):
    return RunEntity.objects.filter(
        status=RunEntity.Status.QUEUED,
        job=job.name,
        entity_type=job.entity_type,
        entity_id__in=entity_ids,
    )


def _check_background_capacity(job: AnyJob, entity_ids: list[int]) -> None:
    limit: int = settings.HAWK_BACKGROUND_QUEUE_LIMIT
    queued = (
        RunEntity.objects.filter(status=RunEntity.Status.QUEUED, queue=JobQueue.BACKGROUND)
        .exclude(pk__in=_queued_rows(job, entity_ids).values("pk"))
        .count()
    )
    if queued + len(entity_ids) > limit:
        raise BackgroundQueueFullError(queued=queued, pushed=len(entity_ids), limit=limit)


def _count_requests(job: AnyJob, entity_ids: list[int]) -> None:
    """Add one request to the count of each entity. `entity_ids` is sorted, so concurrent upserts lock rows in one order."""
    table = EntityRequestCount._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {table} (entity_type, entity_id, count, last_requested_at)
            SELECT %s, entity_id, 1, %s FROM unnest(%s::integer[]) AS entity_id
            ON CONFLICT (entity_type, entity_id)
            DO UPDATE SET count = {table}.count + 1, last_requested_at = EXCLUDED.last_requested_at
            """,
            [job.entity_type.value, timezone.now(), entity_ids],
        )
