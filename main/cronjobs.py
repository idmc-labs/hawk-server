"""Celery beat schedule. main/settings.py sets CELERY_BEAT_SCHEDULE to BEAT_SCHEDULES.

settings.py imports this module, so it imports no Django models or apps.
"""

import typing

from celery.schedules import crontab
from kombu import Queue


class TimeConstants:
    """Durations in seconds and crontab schedules. Crontab times are in CELERY_TIMEZONE."""

    SECONDS_IN_A_MINUTE = 60
    SECONDS_IN_AN_HOUR = 60 * 60
    SECONDS_IN_A_DAY = 24 * 60 * 60
    SECONDS_IN_A_WEEK = 7 * 24 * 60 * 60

    EVERY_MINUTE = crontab(minute="*")
    EVERY_2_MINUTES = crontab(minute="*/2")
    EVERY_HOUR = crontab(minute="0")
    EVERY_DAY = crontab(minute="1", hour="1")
    EVERY_WEEK = crontab(minute="1", hour="1", day_of_week="1")


class CeleryQueue:
    """Celery queues. Names are lowercase: the helm chart puts them in Kubernetes resource names."""

    default = Queue("default")

    ALL = (default,)


class CronJobOption(typing.TypedDict, total=False):
    expire_seconds: float
    """The task is discarded when no worker starts it within this many seconds after beat sends it."""

    time_limit: int
    """Hard time limit in seconds; overrides CELERY_TASK_TIME_LIMIT."""

    soft_time_limit: int
    """Soft time limit in seconds; overrides CELERY_TASK_SOFT_TIME_LIMIT."""


class CronJobSentryConfig(typing.NamedTuple):
    """Sentry Crons monitor settings for one job. Sent with each check-in."""

    checkin_margin: int = 5
    """Minutes Sentry waits for a check-in after the scheduled time before it marks the run missed."""

    max_runtime: int = 30
    """Minutes a run may take before Sentry marks it failed."""

    failure_issue_threshold: int = 1
    """Consecutive failed or missed check-ins before Sentry opens an issue."""

    recovery_threshold: int = 1
    """Consecutive OK check-ins before Sentry resolves the issue."""

    def as_dict(self) -> dict[str, int]:
        return self._asdict()


class CronJob(typing.NamedTuple):
    task: str
    """Dotted name of a registered task."""

    schedule: crontab

    options: CronJobOption

    args: tuple[typing.Any, ...] = ()

    queue: Queue = CeleryQueue.default

    sentry_config: CronJobSentryConfig = CronJobSentryConfig()

    def beat_entry(self) -> dict[str, typing.Any]:
        """The CELERY_BEAT_SCHEDULE entry for this job."""
        options: dict[str, typing.Any] = {"queue": self.queue.name}
        if "expire_seconds" in self.options:
            options["expires"] = self.options["expire_seconds"]
        if "time_limit" in self.options:
            options["time_limit"] = self.options["time_limit"]
        if "soft_time_limit" in self.options:
            options["soft_time_limit"] = self.options["soft_time_limit"]
        return {"task": self.task, "schedule": self.schedule, "args": self.args, "options": options}


# Keys are beat entry names and Sentry Crons monitor slugs: lowercase letters,
# digits, `-` and `_`. Renaming a key creates a new monitor in Sentry.
SCHEDULES: dict[str, CronJob] = {
    "notes-count": CronJob(
        task="apps.notes.tasks.count_notes",
        schedule=TimeConstants.EVERY_MINUTE,
        options=CronJobOption(expire_seconds=TimeConstants.SECONDS_IN_A_MINUTE),
        sentry_config=CronJobSentryConfig(checkin_margin=2, max_runtime=2, failure_issue_threshold=5),
    ),
}

BEAT_SCHEDULES: dict[str, dict[str, typing.Any]] = {name: job.beat_entry() for name, job in SCHEDULES.items()}

SENTRY_MONITOR_CONFIGS: dict[str, dict[str, int]] = {name: job.sentry_config.as_dict() for name, job in SCHEDULES.items()}
