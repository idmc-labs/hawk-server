"""Job result cache: successful outputs by job, job version and the input's cache key fields."""

import datetime as dt
import hashlib
import json
import typing

from django.conf import settings
from django.utils import timezone

from apps.runs.models import JobResultCache

if typing.TYPE_CHECKING:
    from collections.abc import Iterable

    from apps.jobs.base import JobModel
    from apps.jobs.registry import AnyJob

type Output = dict[str, typing.Any]


def cache_key(job: AnyJob, job_input: JobModel) -> str:
    """sha256 hex of the canonical JSON (sorted keys, no whitespace) of the input's cache key fields."""
    fields = job_input.model_dump(mode="json", include=set(job.cache_key_fields))
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def lookup(job: AnyJob, job_version: int, keys: Iterable[str], now: dt.datetime | None = None) -> dict[str, Output]:
    """Unexpired cached outputs of `job_version` for `keys`, by key. Keys without one are left out."""
    rows = JobResultCache.objects.filter(
        job=job.name,
        job_version=job_version,
        key_hash__in=set(keys),
        expires_at__gt=now or timezone.now(),
    ).values_list("key_hash", "output")
    return dict(rows)


def store(job: AnyJob, job_version: int, outputs: dict[str, Output], now: dt.datetime | None = None) -> None:
    """Cache successful `outputs` by key for HAWK_CACHE_TTL_DAYS. An existing entry is replaced."""
    created_at = now or timezone.now()
    expires_at = created_at + dt.timedelta(days=settings.HAWK_CACHE_TTL_DAYS)
    JobResultCache.objects.bulk_create(
        (
            JobResultCache(
                job=job.name,
                job_version=job_version,
                key_hash=key,
                output=output,
                created_at=created_at,
                expires_at=expires_at,
            )
            for key, output in outputs.items()
        ),
        update_conflicts=True,
        unique_fields=("job", "job_version", "key_hash"),
        update_fields=("output", "created_at", "expires_at"),
    )


def purge_expired() -> int:
    """Delete expired entries. Returns how many."""
    deleted, _ = JobResultCache.objects.filter(expires_at__lte=timezone.now()).delete()
    return deleted
