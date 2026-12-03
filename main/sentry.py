import enum
import typing

import sentry_sdk
from banjo_utils.health import make_sentry_traces_sampler_with_health_probe_ignore
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.celery import beat as sentry_celery_beat
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.redis import RedisIntegration
from sentry_sdk.integrations.strawberry import StrawberryIntegration

if typing.TYPE_CHECKING:
    from collections.abc import Mapping

    from sentry_sdk.types import Event, Hint


class SentryTag(enum.StrEnum):
    """Names of the Sentry tags the project sets, for `log_extra(..., sentry_tags=...)` and `sentry_sdk.set_tag()`.

    Tag names: letters, digits, `_`, `.`, `:` and `-`, at most 32 characters.
    """

    APP_TYPE = "app_type"
    """Process type from `DJANGO_APP_TYPE`; `init_sentry()` sets it on the global scope."""


def add_log_record_tags(event: Event, hint: Hint) -> Event:
    """`before_send` hook: add the `tags` of a log record (`log_extra(..., sentry_tags=...)`) to its event.

    The logging integration passes the record in `hint["log_record"]` and drops its `tags` attribute.
    """
    tags = getattr(hint.get("log_record"), "tags", None)
    if isinstance(tags, dict) and tags:
        event["tags"] = {**event.get("tags", {}), **{str(name): str(value) for name, value in tags.items()}}
    return event


sdk_get_monitor_config = sentry_celery_beat._get_monitor_config  # pyright: ignore[reportPrivateUsage]


def set_cron_monitor_configs(monitor_configs: Mapping[str, Mapping[str, int]]) -> None:
    """Add per-job Sentry Crons settings to the monitor config sentry-sdk sends for each beat entry.

    sentry-sdk has no public option for this. Its beat integration builds the config (schedule and
    timezone) in the private `_get_monitor_config(celery_schedule, app, monitor_name)` and calls it by
    module global name, so this replaces that global with a wrapper that adds `monitor_configs[monitor_name]`.
    main/tests/test_cronjobs.py fails when sentry-sdk changes that function.
    """

    def get_monitor_config(celery_schedule: typing.Any, app: typing.Any, monitor_name: str) -> typing.Any:
        config = sdk_get_monitor_config(celery_schedule, app, monitor_name)
        # An empty config means sentry-sdk does not support the schedule and sends no check-in.
        if not config or monitor_name not in monitor_configs:
            return config
        return {**config, **monitor_configs[monitor_name]}

    sentry_celery_beat._get_monitor_config = get_monitor_config  # pyright: ignore[reportPrivateUsage]


def init_sentry(
    *,
    dsn: str,
    environment: str,
    release: str,
    app_type: str,
    traces_sample_rate: float,
    monitor_beat_tasks: bool,
    cron_monitor_configs: Mapping[str, Mapping[str, int]],
) -> bool:
    """Initialize the Sentry SDK for web, worker and beat. Returns False, and does nothing, when `dsn` is empty.

    `monitor_beat_tasks` turns on Sentry Crons check-ins for beat entries; `cron_monitor_configs` maps
    entry names to their monitor settings (`checkin_margin`, `max_runtime`, ...).
    """
    if not dsn:
        return False
    if monitor_beat_tasks:
        set_cron_monitor_configs(cron_monitor_configs)
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release or None,
        # send_default_pii and data_collection stay unset: sentry-sdk then sends no default PII.
        # Returns 0.0 for /healthz/* requests, `traces_sample_rate` for everything else.
        traces_sampler=make_sentry_traces_sampler_with_health_probe_ignore(traces_sample_rate),
        before_send=add_log_record_tags,
        integrations=[
            DjangoIntegration(),
            # The GraphQL view is AsyncGraphQLView.
            StrawberryIntegration(async_execution=True),
            CeleryIntegration(monitor_beat_tasks=monitor_beat_tasks),
            RedisIntegration(),
        ],
    )
    # The global scope applies to every event and transaction of this process.
    sentry_sdk.get_global_scope().set_tag(SentryTag.APP_TYPE, app_type)
    return True
