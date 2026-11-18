from unittest import mock

import pytest
import sentry_sdk
from django.conf import settings
from sentry_sdk.integrations.strawberry import StrawberryIntegration

from main.sentry import init_sentry

INIT_KWARGS = {
    "environment": "alpha",
    "release": "v1.2.3",
    "app_type": "worker",
    "traces_sample_rate": 0.25,
}


def test_sentry_disabled_without_dsn() -> None:
    # Tests run without SENTRY_DSN.
    assert settings.SENTRY_ENABLED is False
    assert sentry_sdk.get_client().is_active() is False


def test_init_skipped_for_empty_dsn() -> None:
    with mock.patch("sentry_sdk.init") as init:
        assert init_sentry(dsn="", **INIT_KWARGS) is False
    init.assert_not_called()


def test_init_options() -> None:
    with mock.patch("sentry_sdk.init") as init, mock.patch("sentry_sdk.get_global_scope") as global_scope:
        assert init_sentry(dsn="https://key@sentry.example.com/1", **INIT_KWARGS) is True
    options = init.call_args.kwargs
    assert options["dsn"] == "https://key@sentry.example.com/1"
    assert options["environment"] == "alpha"
    assert options["release"] == "v1.2.3"
    assert options["send_default_pii"] is False
    strawberry = next(i for i in options["integrations"] if isinstance(i, StrawberryIntegration))
    assert strawberry.async_execution is True
    global_scope.return_value.set_tag.assert_called_once_with("app_type", "worker")


def test_empty_release_lets_sdk_decide() -> None:
    with mock.patch("sentry_sdk.init") as init, mock.patch("sentry_sdk.get_global_scope"):
        init_sentry(dsn="https://key@sentry.example.com/1", **{**INIT_KWARGS, "release": ""})
    assert init.call_args.kwargs["release"] is None


@pytest.mark.parametrize(
    ("sampling_context", "rate"),
    [
        ({"asgi_scope": {"path": "/healthz/live/"}}, 0.0),
        ({"asgi_scope": {"path": "/healthz/ready/"}}, 0.0),
        ({"wsgi_environ": {"PATH_INFO": "/healthz/live"}}, 0.0),
        ({"asgi_scope": {"path": "/graphql/"}}, 0.25),
        ({}, 0.25),  # Celery task, no request
    ],
)
def test_traces_sampler_drops_health_probes(sampling_context: dict, rate: float) -> None:
    with mock.patch("sentry_sdk.init") as init, mock.patch("sentry_sdk.get_global_scope"):
        init_sentry(dsn="https://key@sentry.example.com/1", **INIT_KWARGS)
    traces_sampler = init.call_args.kwargs["traces_sampler"]
    assert traces_sampler(sampling_context) == rate
