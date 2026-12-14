"""Output version of each job, per data-team package version.

A job's version goes up only when its output changes. Every entry is kept. While the jobs
are mocked the active entry is "mock"; with the data-team package it is the installed
package version.
"""

import itertools
import typing

from packaging.version import Version

if typing.TYPE_CHECKING:
    from collections.abc import Iterable

ACTIVE_VERSIONS_KEY = "mock"

JOB_VERSIONS: dict[str, dict[str, int]] = {
    "mock": {
        "fill_pcode": 1,
        "fill_event_narrative": 1,
        "fill_public_figure_analysis": 1,
    },
}


def active_job_versions() -> dict[str, int]:
    return JOB_VERSIONS[ACTIVE_VERSIONS_KEY]


def _entry_order(key: str) -> tuple[int, Version]:
    return (0, Version("0")) if key == "mock" else (1, Version(key))


def check_job_versions(job_versions: dict[str, dict[str, int]], active_key: str, job_names: Iterable[str]) -> list[str]:
    """Problems in `job_versions`: no active entry, a job missing from it, or a version that decreases.

    Entries are ordered "mock" first, then by package version.
    """
    if active_key not in job_versions:
        return [f"JOB_VERSIONS has no entry for {active_key!r}"]
    problems = [
        f"JOB_VERSIONS[{active_key!r}] has no version for {name!r}"
        for name in job_names
        if name not in job_versions[active_key]
    ]
    ordered = sorted(job_versions, key=_entry_order)
    for previous, current in itertools.pairwise(ordered):
        for name, version in job_versions[current].items():
            before = job_versions[previous].get(name)
            if before is not None and version < before:
                problems.append(f"{name!r} version decreases from {before} in {previous!r} to {version} in {current!r}")
    return problems
