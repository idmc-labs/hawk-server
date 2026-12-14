"""fill_pcode: the admin-area pcode of a figure location from its coordinates."""

import typing

from pydantic import Field

from apps.jobs.base import EntityType, Job, JobModel, JobQueue
from apps.jobs.mocks import fill_pcode as mock
from apps.jobs.mocks import mock_runner


class FillPcodeInput(JobModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    country_code: str = Field(min_length=2, max_length=3, description="ISO3 code of the figure's country")


class FillPcodePreconditions(JobModel):
    hawk_hash: str


class FillPcodeOutput(JobModel):
    pcode: str
    pcode_source: str
    pcode_accuracy: typing.Literal["ADM0", "ADM1", "ADM2", "ADM3", "ADM4", "ADM5"]


FILL_PCODE = Job(
    name="fill_pcode",
    entity_type=EntityType.FIGURE_LOCATION,
    input_model=FillPcodeInput,
    preconditions_model=FillPcodePreconditions,
    output_model=FillPcodeOutput,
    cache_key_fields=("lat", "lon", "country_code"),
    allowed_queues=(JobQueue.BACKGROUND,),
    default_queue=JobQueue.BACKGROUND,
    push_max_entities=1000,
    batch_size=200,
    concurrency=2,
    runner=mock_runner(mock.compute),
)
