"""Job definitions: what Helix pushes for a job, what the job returns, and how Hawk runs it."""

import dataclasses
import re
import typing

from django.db import models
from pydantic import BaseModel, ConfigDict, field_validator

if typing.TYPE_CHECKING:
    from collections.abc import Callable, Sequence


class EntityType(models.TextChoices):
    """Helix entity a job fills. `lock_code` is the first key of the entity's advisory lock."""

    EVENT = "event", "Event"
    FIGURE_LOCATION = "figure_location", "Figure location"
    REPORT = "report", "Report"

    @property
    def lock_code(self) -> int:
        return _ENTITY_TYPE_LOCK_CODES[self]


# Stable values: they key Postgres advisory locks (pg_advisory_lock(int4, int4)).
_ENTITY_TYPE_LOCK_CODES: dict[EntityType, int] = {
    EntityType.EVENT: 1,
    EntityType.FIGURE_LOCATION: 2,
    EntityType.REPORT: 3,
}


class JobQueue(models.TextChoices):
    """Hawk queue a push lands in. Priority entities are claimed first and never refused for capacity."""

    BACKGROUND = "background", "Background"
    PRIORITY = "priority", "Priority"


class JobModel(BaseModel):
    """Base of every job input, preconditions and output model.

    Rejects unknown fields and the values a Postgres `jsonb` column cannot store: infinite and NaN
    floats, and strings containing NUL.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    @field_validator("*", mode="after")
    @classmethod
    def _no_nul(cls, value: typing.Any) -> typing.Any:
        if _has_nul(value):
            raise ValueError("Strings must not contain NUL (\\u0000)")
        return value


def _has_nul(value: typing.Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(key) or _has_nul(item) for key, item in value.items())
    if isinstance(value, list | tuple | set | frozenset):
        return any(_has_nul(item) for item in value)
    return False


@dataclasses.dataclass(frozen=True)
class Item[InputT: JobModel]:
    """One entity of a batch: the Helix id and the job input."""

    entity_id: int
    input: InputT


@dataclasses.dataclass(frozen=True)
class Ok[OutputT: JobModel]:
    output: OutputT


@dataclasses.dataclass(frozen=True)
class Err:
    reason: str


type Result[OutputT: JobModel] = Ok[OutputT] | Err

_NAME_PATTERN = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")


@dataclasses.dataclass(frozen=True, kw_only=True)
class Job[InputT: JobModel, PreconditionsT: JobModel, OutputT: JobModel]:
    """A job Helix can push entities to. `runner` is the adapter to the data team's code (mocks for now)."""

    name: str
    """Lowercase with underscores; also the Helix trigger action. Push route: `/api/v1/push/<name with hyphens>/`."""

    entity_type: EntityType
    input_model: type[InputT]
    preconditions_model: type[PreconditionsT]
    """Fields Helix checks on write-back; Hawk passes them back unchanged."""

    output_model: type[OutputT]
    cache_key_fields: tuple[str, ...]
    """Input fields that determine the output; results are cached by them."""

    allowed_queues: tuple[JobQueue, ...]
    default_queue: JobQueue
    push_max_entities: int
    """Most entities one push may carry."""

    batch_size: int
    """Entities per `run` call."""

    concurrency: int
    """Most batches of this job running at once."""

    runner: Callable[[Job[InputT, PreconditionsT, OutputT], Sequence[Item[InputT]]], list[Result[OutputT]]]

    def __post_init__(self) -> None:
        if not _NAME_PATTERN.fullmatch(self.name):
            raise ValueError(f"Job name {self.name!r} must be lowercase words joined by underscores")
        unknown = set(self.cache_key_fields) - set(self.input_model.model_fields)
        if not self.cache_key_fields or unknown:
            raise ValueError(f"{self.name}: cache_key_fields must be input fields, unknown: {sorted(unknown)}")
        if not self.allowed_queues or self.default_queue not in self.allowed_queues:
            raise ValueError(f"{self.name}: default_queue {self.default_queue} is not in allowed_queues")
        if min(self.push_max_entities, self.batch_size, self.concurrency) < 1:
            raise ValueError(f"{self.name}: push_max_entities, batch_size and concurrency must be positive")

    @property
    def trigger_action(self) -> str:
        """Helix trigger action of the write-back."""
        return self.name

    @property
    def slug(self) -> str:
        """URL form of the name."""
        return self.name.replace("_", "-")

    @property
    def version(self) -> int:
        """Version of this job's output in the active JOB_VERSIONS entry."""
        from apps.jobs.versions import active_job_versions  # noqa: PLC0415  # versions has no job imports

        return active_job_versions()[self.name]

    def run(self, batch: Sequence[Item[InputT]]) -> list[Result[OutputT]]:
        """Run one batch. Returns one result per item, in order."""
        results = self.runner(self, batch)
        if len(results) != len(batch):
            raise RuntimeError(f"{self.name}: runner returned {len(results)} results for {len(batch)} items")
        return results
