import enum

import sentry_sdk
from banjo_utils.health import make_sentry_traces_sampler_with_health_probe_ignore
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.redis import RedisIntegration
from sentry_sdk.integrations.strawberry import StrawberryIntegration
from sentry_sdk.types import Event, Hint


class SentryTag(enum.StrEnum):
    """Names of the Sentry tags the project sets, for `log_extra(..., sentry_tags=...)` and `sentry_sdk.set_tag()`.

    Tag names: letters, digits, `_`, `.`, `:` and `-`, at most 32 characters.
    """

    NOTE_ID = "note_id"


def add_log_record_tags(event: Event, hint: Hint) -> Event:
    """`before_send` hook: add the `tags` of a log record (`log_extra(..., sentry_tags=...)`) to its event.

    The logging integration passes the record in `hint["log_record"]` and drops its `tags` attribute.
    """
    tags = getattr(hint.get("log_record"), "tags", None)
    if isinstance(tags, dict) and tags:
        event["tags"] = {**event.get("tags", {}), **{str(name): str(value) for name, value in tags.items()}}
    return event


def init_sentry(
    *,
    dsn: str,
    environment: str,
    release: str,
    app_type: str,
    traces_sample_rate: float,
) -> bool:
    """Initialize the Sentry SDK for web, worker and beat. Returns False, and does nothing, when `dsn` is empty."""
    if not dsn:
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release or None,
        send_default_pii=False,
        # Returns 0.0 for /healthz/* requests, `traces_sample_rate` for everything else.
        traces_sampler=make_sentry_traces_sampler_with_health_probe_ignore(traces_sample_rate),
        before_send=add_log_record_tags,
        integrations=[
            DjangoIntegration(),
            # The GraphQL view is AsyncGraphQLView.
            StrawberryIntegration(async_execution=True),
            CeleryIntegration(),
            RedisIntegration(),
        ],
    )
    # The global scope applies to every event and transaction of this process.
    sentry_sdk.get_global_scope().set_tag("app_type", app_type)
    return True
