"""fill_event_narrative: a narrative for an event. Input fields are provisional (OD-34)."""

import datetime as dt

from pydantic import Field

from apps.jobs.base import EntityType, Job, JobModel, JobQueue
from apps.jobs.mocks import fill_event_narrative as mock
from apps.jobs.mocks import mock_runner


class FillEventNarrativeInput(JobModel):
    name: str
    start_date: dt.date
    end_date: dt.date
    countries: list[str] = Field(description="ISO3 codes")
    cause: str
    event_narrative: str | None = None


class FillEventNarrativePreconditions(JobModel):
    hawk_hash: str


class FillEventNarrativeOutput(JobModel):
    event_narrative_hawk: str


FILL_EVENT_NARRATIVE = Job(
    name="fill_event_narrative",
    entity_type=EntityType.EVENT,
    input_model=FillEventNarrativeInput,
    preconditions_model=FillEventNarrativePreconditions,
    output_model=FillEventNarrativeOutput,
    cache_key_fields=("name", "start_date", "end_date", "countries", "cause", "event_narrative"),
    allowed_queues=(JobQueue.BACKGROUND,),
    default_queue=JobQueue.BACKGROUND,
    push_max_entities=100,
    batch_size=10,
    concurrency=1,
    runner=mock_runner(mock.compute),
)
