import inspect
import itertools
import typing
from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from banjo_utils.celery_health.persistent import HeartbeatPersistentScheduler
from celery.schedules import crontab, schedule
from celery.schedules import schedule as celery_schedule
from django.conf import settings
from kombu import Queue
from sentry_sdk.integrations.celery import beat as sentry_celery_beat

from main.celery import app as celery_app
from main.cronjobs import (
    BEAT_SCHEDULES,
    SCHEDULES,
    SENTRY_MONITOR_CONFIGS,
    CeleryQueue,
    CronJob,
    CronJobOption,
    CronJobSentryConfig,
    TimeConstants,
)
from main.sentry import sdk_get_monitor_config
from main.testing import capture_sentry

if typing.TYPE_CHECKING:
    from pathlib import Path

    from sentry_sdk.envelope import Envelope

# Long enough to hold two runs of a monthly crontab.
WINDOW = timedelta(days=62)


@celery_app.task(name="main.tests.test_cronjobs.noop_task")
def noop_task() -> None:
    """Task of TEST_JOB."""


# The beat and check-in tests run this job instead of one of SCHEDULES, so they do not
# change when the project's jobs change.
TEST_JOB_NAME = "test-job"
TEST_JOB = CronJob(
    task="main.tests.test_cronjobs.noop_task",
    schedule=TimeConstants.EVERY_MINUTE,
    options=CronJobOption(expire_seconds=TimeConstants.SECONDS_IN_A_MINUTE),
    sentry_config=CronJobSentryConfig(checkin_margin=2, max_runtime=2, failure_issue_threshold=5),
)
TEST_MONITOR_CONFIGS = {TEST_JOB_NAME: TEST_JOB.sentry_config.as_dict()}


def _shortest_interval(schedule: crontab | celery_schedule) -> timedelta:
    """Shortest time between two runs of `schedule` within WINDOW, or WINDOW when it runs at most once."""
    if not isinstance(schedule, crontab):
        return typing.cast("timedelta", schedule.run_every)  # pyright: ignore[reportAttributeAccessIssue]
    # Parsed crontab fields: sets of minutes, hours, weekdays (0 is Sunday), days and months.
    cron: typing.Any = schedule
    start = datetime(2026, 1, 1, tzinfo=UTC)
    runs = [
        moment
        for minute in range(int(WINDOW.total_seconds()) // 60)
        if (moment := start + timedelta(minutes=minute)).minute in cron.minute
        and moment.hour in cron.hour
        and moment.isoweekday() % 7 in cron.day_of_week
        and moment.day in cron.day_of_month
        and moment.month in cron.month_of_year
    ]
    if len(runs) < 2:
        return WINDOW
    return min(later - earlier for earlier, later in itertools.pairwise(runs))


def _check_ins(envelopes: list[Envelope]) -> list[dict[str, typing.Any]]:
    return [
        payload
        for envelope in envelopes
        for item in envelope.items
        if item.type == "check_in" and (payload := item.payload.json)
    ]


def _tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> mock.MagicMock:
    """Run one beat tick with only TEST_JOB, due. Returns the mocked `apply_async`, which beat calls to send the task."""
    heartbeat = tmp_path / "beat_heartbeat"
    monkeypatch.setenv("BANJO_CELERY_HEARTBEAT_FILE", str(heartbeat))
    with mock.patch.dict(BEAT_SCHEDULES, {TEST_JOB_NAME: TEST_JOB.beat_entry()}, clear=True):
        scheduler = HeartbeatPersistentScheduler(app=celery_app, schedule_filename=str(tmp_path / "celerybeat-schedule"))
    try:
        entry = scheduler.schedule[TEST_JOB_NAME]
        entry.last_run_at = entry.default_now() - timedelta(hours=1)
        with (
            mock.patch.object(scheduler, "apply_async") as apply_async,
            mock.patch.object(HeartbeatPersistentScheduler, "producer", None),
        ):
            scheduler.tick()
    finally:
        scheduler.close()
    assert heartbeat.exists()
    return apply_async


def test_beat_schedule_comes_from_cronjobs() -> None:
    assert settings.CELERY_BEAT_SCHEDULE is BEAT_SCHEDULES
    assert {name: job.beat_entry() for name, job in SCHEDULES.items()} == BEAT_SCHEDULES
    assert {name: job.sentry_config.as_dict() for name, job in SCHEDULES.items()} == SENTRY_MONITOR_CONFIGS


def test_beat_entry_defaults() -> None:
    assert TEST_JOB.beat_entry() == {
        "task": "main.tests.test_cronjobs.noop_task",
        "schedule": TimeConstants.EVERY_MINUTE,
        "args": (),
        "options": {"queue": "default", "expires": 60},
    }


def test_beat_entry_maps_options() -> None:
    job = CronJob(
        task="apps.example.tasks.sync",
        schedule=TimeConstants.EVERY_HOUR,
        options=CronJobOption(expire_seconds=600, time_limit=300, soft_time_limit=240),
        args=("all",),
        queue=Queue("slow"),
    )
    assert job.beat_entry() == {
        "task": "apps.example.tasks.sync",
        "schedule": TimeConstants.EVERY_HOUR,
        "args": ("all",),
        "options": {"queue": "slow", "expires": 600, "time_limit": 300, "soft_time_limit": 240},
    }


def test_queues() -> None:
    assert CeleryQueue.default.name == settings.CELERY_TASK_DEFAULT_QUEUE
    for queue in CeleryQueue.ALL:
        assert queue.name == queue.name.lower()
    for name, job in SCHEDULES.items():
        assert job.queue in CeleryQueue.ALL, name


@pytest.mark.parametrize("name", SCHEDULES)
def test_job_expires_within_its_interval(name: str) -> None:
    job = SCHEDULES[name]
    assert "expire_seconds" in job.options, f"{name}: set options=CronJobOption(expire_seconds=...)"
    assert job.options["expire_seconds"] <= _shortest_interval(job.schedule).total_seconds(), name


def test_shortest_interval() -> None:
    assert _shortest_interval(crontab(minute="*")) == timedelta(minutes=1)
    assert _shortest_interval(crontab(minute="0,10", hour="3")) == timedelta(minutes=10)
    assert _shortest_interval(crontab(minute="1", hour="1", day_of_week="1")) == timedelta(days=7)
    assert _shortest_interval(crontab(minute="0", hour="0", day_of_month="1", month_of_year="6")) == WINDOW


def test_sentry_sdk_monitor_config_hook() -> None:
    """main.sentry.set_cron_monitor_configs replaces this private sentry-sdk function.

    When this fails after a sentry-sdk upgrade, check sentry_sdk/integrations/celery/beat.py for a
    public per-monitor option or the new function, then update main/sentry.py.
    """
    assert sdk_get_monitor_config is sentry_celery_beat._get_monitor_config  # pyright: ignore[reportPrivateUsage]
    assert list(inspect.signature(sdk_get_monitor_config).parameters) == ["celery_schedule", "app", "monitor_name"]
    # Looked up by global name at call time, so replacing the module attribute takes effect.
    assert "_get_monitor_config" in sentry_celery_beat._apply_crons_data_to_schedule_entry.__code__.co_names  # pyright: ignore[reportPrivateUsage]


def test_beat_tick_sends_check_in_with_job_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with capture_sentry(monitor_beat_tasks=True, cron_monitor_configs=TEST_MONITOR_CONFIGS) as envelopes:
        apply_async = _tick(tmp_path, monkeypatch)
    [entry] = [call.args[0] for call in apply_async.call_args_list]
    assert entry.name == TEST_JOB_NAME
    headers = entry.options["headers"]
    expected_config = {
        "schedule": {"type": "crontab", "value": "* * * * *"},
        "timezone": "UTC",
        "checkin_margin": 2,
        "max_runtime": 2,
        "failure_issue_threshold": 5,
        "recovery_threshold": 1,
    }
    assert headers["sentry-monitor-slug"] == TEST_JOB_NAME
    assert headers["sentry-monitor-config"] == expected_config
    [check_in] = _check_ins(envelopes)
    assert check_in["monitor_slug"] == TEST_JOB_NAME
    assert check_in["status"] == "in_progress"
    assert check_in["monitor_config"] == expected_config
    assert check_in["check_in_id"] == headers["sentry-monitor-check-in-id"]


def test_beat_tick_without_crons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with capture_sentry(monitor_beat_tasks=False, cron_monitor_configs=TEST_MONITOR_CONFIGS) as envelopes:
        apply_async = _tick(tmp_path, monkeypatch)
    [entry] = [call.args[0] for call in apply_async.call_args_list]
    assert "headers" not in entry.options
    assert _check_ins(envelopes) == []


def test_beat_tick_without_sentry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Tests run without SENTRY_DSN, as local development does.
    apply_async = _tick(tmp_path, monkeypatch)
    [entry] = [call.args[0] for call in apply_async.call_args_list]
    assert "headers" not in entry.options


def test_unsupported_schedule_sends_no_check_in() -> None:
    with capture_sentry(monitor_beat_tasks=True, cron_monitor_configs={"short": {"max_runtime": 1}}):
        # sentry-sdk does not support intervals below a minute and returns an empty config.
        assert sentry_celery_beat._get_monitor_config(schedule(timedelta(seconds=30)), celery_app, "short") == {}  # pyright: ignore[reportPrivateUsage]
    assert sentry_celery_beat._get_monitor_config is sdk_get_monitor_config  # pyright: ignore[reportPrivateUsage]


def test_worker_sends_ok_check_in() -> None:
    headers: dict[str, typing.Any] = {
        "sentry-monitor-slug": TEST_JOB_NAME,
        "sentry-monitor-config": {"checkin_margin": 2},
        "sentry-monitor-check-in-id": "abc123",
    }
    with capture_sentry(monitor_beat_tasks=True, cron_monitor_configs=TEST_MONITOR_CONFIGS) as envelopes:
        noop_task.apply(headers=headers)
    [check_in] = _check_ins(envelopes)
    assert check_in["monitor_slug"] == TEST_JOB_NAME
    assert check_in["check_in_id"] == "abc123"
    assert check_in["status"] == "ok"
