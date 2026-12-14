"""fill_public_figure_analysis: the public figure analysis of a report. Input fields are provisional (OD-35)."""

import datetime as dt

from apps.jobs.base import EntityType, Job, JobModel, JobQueue
from apps.jobs.mocks import fill_public_figure_analysis as mock
from apps.jobs.mocks import mock_runner


class FillPublicFigureAnalysisInput(JobModel):
    iso3: str
    year: int
    cause: str
    category: str
    sources: list[str]
    source_types: list[str]
    hazard_types: list[str]
    units: list[str]
    household_size_used: bool
    previous_aggregate: float | None = None
    current_aggregate: float | None = None
    expert_analysis: str | None = None


class FillPublicFigureAnalysisPreconditions(JobModel):
    modified_at: dt.datetime
    unrounded_aggregate: float


class FillPublicFigureAnalysisOutput(JobModel):
    public_figure_analysis_hawk: str


FILL_PUBLIC_FIGURE_ANALYSIS = Job(
    name="fill_public_figure_analysis",
    entity_type=EntityType.REPORT,
    input_model=FillPublicFigureAnalysisInput,
    preconditions_model=FillPublicFigureAnalysisPreconditions,
    output_model=FillPublicFigureAnalysisOutput,
    cache_key_fields=tuple(FillPublicFigureAnalysisInput.model_fields),
    allowed_queues=(JobQueue.PRIORITY,),
    default_queue=JobQueue.PRIORITY,
    push_max_entities=100,
    batch_size=10,
    concurrency=1,
    runner=mock_runner(mock.compute),
)
