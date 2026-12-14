"""Stand-ins for the data team's jobs: deterministic output from the input.

HAWK_MOCK_DELAY_SECONDS sleeps per entity; HAWK_MOCK_FAILURE_RATE fails that share of
entities, chosen by a hash of the job name and entity id, so the same entities fail on
every run.
"""

import hashlib
import time
import typing

from django.conf import settings

from apps.jobs.base import Err, Ok

if typing.TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from apps.jobs.base import Item, Job, JobModel, Result


def mock_runner[InputT: JobModel, OutputT: JobModel](
    compute: Callable[[InputT], dict[str, typing.Any]],
) -> Callable[[Job[InputT, typing.Any, OutputT], Sequence[Item[InputT]]], list[Result[OutputT]]]:
    """Runner that applies `compute` to each item, with the configured delay and failures.

    `compute` returns the output fields; the job's output model validates them.
    """

    def run(job: Job[InputT, typing.Any, OutputT], batch: Sequence[Item[InputT]]) -> list[Result[OutputT]]:
        delay: float = settings.HAWK_MOCK_DELAY_SECONDS
        failure_rate: float = settings.HAWK_MOCK_FAILURE_RATE
        results: list[Result[OutputT]] = []
        for item in batch:
            if delay:
                time.sleep(delay)
            if _hash_fraction(f"{job.name}:{item.entity_id}") < failure_rate:
                results.append(Err(f"mock failure (HAWK_MOCK_FAILURE_RATE={failure_rate})"))
            else:
                results.append(Ok(job.output_model.model_validate(compute(item.input))))
        return results

    return run


def _hash_fraction(value: str) -> float:
    """Number in [0, 1) derived from `value`."""
    return int(hashlib.sha256(value.encode()).hexdigest()[:8], 16) / 2**32
