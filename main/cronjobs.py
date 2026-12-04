"""Celery beat schedule. main/settings.py sets CELERY_BEAT_SCHEDULE to BEAT_SCHEDULES.

settings.py imports this module, so it imports no Django models or apps.
"""

import typing
from datetime import timedelta

from celery.schedules import crontab
from celery.schedules import schedule as interval
from kombu import Queue


class TimeConstants:
    """Durations in seconds and crontab schedules. Crontab times are in CELERY_TIMEZONE."""

    SECONDS_IN_A_MINUTE = 60
    SECONDS_IN_AN_HOUR = 60 * 60
    SECONDS_IN_A_DAY = 24 * 60 * 60
    SECONDS_IN_A_WEEK = 7 * 24 * 60 * 60

    EVERY_30_SECONDS = interval(run_every=30)
    EVERY_MINUTE = crontab(minute="*")
    EVERY_2_MINUTES = crontab(minute="*/2")
    EVERY_HOUR = crontab(minute="0")
    EVERY_DAY = crontab(minute="1", hour="1")
    EVERY_WEEK = crontab(minute="1", hour="1", day_of_week="1")


class SettingInterval(interval):
    """Every `minutes_setting` minutes: a Django setting, read each time beat checks the schedule.

    settings.py imports this module before it reads the environment, so the period is looked up lazily.
    """

    def __init__(self, minutes_setting: str) -> None:
        self.minutes_setting = minutes_setting
        super().__init__()

    @property
    def run_every(self) -> timedelta:
        from django.conf import settings  # noqa: PLC0415

        return timedelta(minutes=getattr(settings, self.minutes_setting))

    @run_every.setter
    def run_every(self, value: typing.Any) -> None:
        """schedule.__init__ assigns run_every; the setting takes its place."""

    @typing.override
    def __reduce__(self) -> typing.Any:
        return self.__class__, (self.minutes_setting,)


class CeleryQueue:
    """Celery queues. Names are lowercase: the helm chart puts them in Kubernetes resource names."""

    default = Queue("default")
    jobs = Queue("jobs")
    """Queue drains only (apps.runs.tasks.drain_queue): long job runs, on their own workers."""

    ALL = (default, jobs)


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

    schedule: crontab | interval
    """An interval below a minute gets no Sentry Crons check-ins."""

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
    # Backstop for lost nudges: pushes enqueue a drain on commit.
    "drain-queue": CronJob(
        task="apps.runs.tasks.drain_queue",
        schedule=TimeConstants.EVERY_30_SECONDS,
        options=CronJobOption(expire_seconds=30),
        queue=CeleryQueue.jobs,
    ),
    "reap-stale-claims": CronJob(
        task="apps.runs.tasks.reap_stale_claims",
        schedule=TimeConstants.EVERY_MINUTE,
        options=CronJobOption(expire_seconds=TimeConstants.SECONDS_IN_A_MINUTE),
        sentry_config=CronJobSentryConfig(checkin_margin=2, max_runtime=2, failure_issue_threshold=5),
    ),
    "flush-writebacks": CronJob(
        task="apps.runs.tasks.flush_writebacks",
        schedule=SettingInterval("HAWK_WRITEBACK_INTERVAL_MINUTES"),
        options=CronJobOption(expire_seconds=TimeConstants.SECONDS_IN_A_MINUTE),
    ),
    "purge-expired-cache": CronJob(
        task="apps.runs.tasks.purge_expired_cache",
        schedule=TimeConstants.EVERY_DAY,
        options=CronJobOption(expire_seconds=TimeConstants.SECONDS_IN_AN_HOUR),
    ),
}

BEAT_SCHEDULES: dict[str, dict[str, typing.Any]] = {name: job.beat_entry() for name, job in SCHEDULES.items()}

SENTRY_MONITOR_CONFIGS: dict[str, dict[str, int]] = {name: job.sentry_config.as_dict() for name, job in SCHEDULES.items()}
