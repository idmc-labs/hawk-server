from apps.jobs.registry import JOBS
from apps.jobs.versions import ACTIVE_VERSIONS_KEY, JOB_VERSIONS, check_job_versions


def test_job_versions_are_consistent() -> None:
    assert check_job_versions(JOB_VERSIONS, ACTIVE_VERSIONS_KEY, [job.name for job in JOBS]) == []


def test_jobs_read_their_version_from_the_active_entry() -> None:
    assert {job.name: job.version for job in JOBS} == JOB_VERSIONS[ACTIVE_VERSIONS_KEY]


def test_missing_active_entry() -> None:
    assert check_job_versions({"mock": {"a": 1}}, "1.0.0", ["a"]) == ["JOB_VERSIONS has no entry for '1.0.0'"]


def test_registered_job_missing_from_active_entry() -> None:
    assert check_job_versions({"mock": {"a": 1}}, "mock", ["a", "b"]) == ["JOB_VERSIONS['mock'] has no version for 'b'"]


def test_version_decrease_between_consecutive_entries() -> None:
    versions = {
        "1.10.0": {"a": 2, "b": 3},
        "mock": {"a": 1, "b": 1},
        "1.2.0": {"a": 2, "b": 4},
    }
    # Order: mock, 1.2.0, 1.10.0 (packaging order, not string order).
    assert check_job_versions(versions, "1.10.0", ["a", "b"]) == ["'b' version decreases from 4 in '1.2.0' to 3 in '1.10.0'"]
