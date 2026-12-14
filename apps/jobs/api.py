import typing

from django.http import HttpRequest  # noqa: TC002  # django-ninja reads route annotations at runtime
from ninja import Router, Schema

from apps.jobs.registry import JOBS
from main.api_errors import UNAUTHORIZED

router = Router(tags=["jobs"])


class JobVersion(Schema):
    version: int


@router.get(
    "/",
    response={200: dict[str, JobVersion], **UNAUTHORIZED},
    operation_id="list_jobs",
    summary="Job versions by trigger action",
)
def list_jobs(request: HttpRequest) -> dict[str, typing.Any]:
    """Output version of each job, keyed by its Helix trigger action."""
    return {job.trigger_action: {"version": job.version} for job in JOBS}
