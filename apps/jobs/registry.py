"""Every job Hawk runs. Push routes, the queue and the write-back iterate JOBS."""

import typing

from apps.jobs.fill_event_narrative import FILL_EVENT_NARRATIVE
from apps.jobs.fill_pcode import FILL_PCODE
from apps.jobs.fill_public_figure_analysis import FILL_PUBLIC_FIGURE_ANALYSIS

if typing.TYPE_CHECKING:
    from apps.jobs.base import Job

type AnyJob = Job[typing.Any, typing.Any, typing.Any]

JOBS: tuple[AnyJob, ...] = (
    FILL_PCODE,
    FILL_EVENT_NARRATIVE,
    FILL_PUBLIC_FIGURE_ANALYSIS,
)

_JOBS_BY_NAME: dict[str, AnyJob] = {job.name: job for job in JOBS}


def get_job(name: str) -> AnyJob:
    """The job named `name`. Raises KeyError for an unknown name."""
    return _JOBS_BY_NAME[name]
