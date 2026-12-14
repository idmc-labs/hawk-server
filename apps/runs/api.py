"""Push routes: `POST /api/v1/push/<job>/`, one per job in the registry."""

import typing
import uuid  # django-ninja reads schema annotations at runtime

from django.http import HttpRequest  # noqa: TC002  # django-ninja reads route annotations at runtime
from ninja import Router, Schema, Status
from pydantic import ConfigDict, Field, create_model, model_validator

from apps.jobs.base import JobQueue
from apps.jobs.registry import JOBS
from apps.runs.push import BackgroundQueueFullError, PushedEntity, push_entities
from main.api_errors import INVALID_BODY, UNAUTHORIZED, ErrorDetail

if typing.TYPE_CHECKING:
    from apps.api_clients.models import ApiClient
    from apps.jobs.registry import AnyJob

router = Router(tags=["push"])

# Helix ids are int4.
MAX_ENTITY_ID = 2**31 - 1


class PushAccepted(Schema):
    run_id: uuid.UUID
    run_url: str = Field(description="Absolute URL of the run page")
    accepted: int = Field(description="Entities queued")


class _PushRequestBase(Schema):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _unique_ids(self) -> typing.Self:
        ids = [entity.id for entity in self.entities]  # pyright: ignore[reportAttributeAccessIssue]
        if len(ids) != len(set(ids)):
            raise ValueError("Entity ids must be unique within a push")
        return self


def _pascal(name: str) -> str:
    return "".join(part.title() for part in name.split("_"))


def _request_model(job: AnyJob) -> type[Schema]:
    # Field types built at runtime; pydantic accepts them, static checkers cannot follow them.
    prefix = _pascal(job.name)
    entity_model: typing.Any = create_model(
        f"{prefix}PushEntity",
        __config__=ConfigDict(extra="forbid"),
        id=(int, Field(ge=1, le=MAX_ENTITY_ID, description="Helix id of the entity")),
        preconditions=(job.preconditions_model, ...),
        input=(job.input_model, ...),
    )
    queues: typing.Any = typing.Literal[*(queue.value for queue in job.allowed_queues)]
    entities: typing.Any = list[entity_model]
    return create_model(
        f"{prefix}PushRequest",
        __base__=_PushRequestBase,
        queue=(queues, Field(default=job.default_queue.value)),
        entities=(entities, Field(min_length=1, max_length=job.push_max_entities)),
    )


def _add_push_route(job: AnyJob) -> None:
    request_model = _request_model(job)

    def push(request: HttpRequest, body: request_model) -> Status[dict[str, typing.Any]]:  # pyright: ignore[reportInvalidTypeForm]
        api_client: ApiClient = request.auth  # pyright: ignore[reportAttributeAccessIssue]
        entities = [
            PushedEntity(
                id=entity.id,
                preconditions=entity.preconditions.model_dump(mode="json"),
                input=entity.input.model_dump(mode="json"),
            )
            for entity in body.entities
        ]
        try:
            run = push_entities(job, api_client, JobQueue(body.queue), entities)
        except BackgroundQueueFullError as error:
            return Status(429, {"detail": str(error)})
        return Status(202, {"run_id": run.public_id, "run_url": run.url, "accepted": run.accepted})

    router.add_api_operation(
        f"/{job.slug}/",
        ["POST"],
        push,
        response={202: PushAccepted, **UNAUTHORIZED, **INVALID_BODY, 429: ErrorDetail},
        operation_id=f"push_{job.name}",
        summary=f"Queue entities for {job.name}",
        description=(
            f"Queue {job.entity_type.label} entities for {job.name}. At most {job.push_max_entities} entities; "
            f"queues: {', '.join(job.allowed_queues)} (default {job.default_queue}). 429 when the background "
            "queue is full; nothing is queued then."
        ),
    )


for _job in JOBS:
    _add_push_route(_job)
