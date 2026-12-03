import typing
from unittest import mock

import pytest
import sentry_sdk
from django.conf import settings
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.celery import beat as sentry_celery_beat
from sentry_sdk.integrations.strawberry import StrawberryIntegration

from main.sentry import init_sentry, sdk_get_monitor_config
from main.testing import capture_sentry

if typing.TYPE_CHECKING:
    from collections.abc import Iterator


def init_kwargs(**overrides: typing.Any) -> dict[str, typing.Any]:
    """`init_sentry()` arguments other than `dsn`, with `overrides` applied."""
    return {
        "environment": "alpha",
        "release": "v1.2.3",
        "app_type": "worker",
        "traces_sample_rate": 0.25,
        "monitor_beat_tasks": True,
        "cron_monitor_configs": {"job": {"max_runtime": 2}},
        **overrides,
    }


@pytest.fixture(autouse=True)
def restore_sdk_monitor_config() -> Iterator[None]:
    """init_sentry() with crons on replaces sentry-sdk's beat monitor config function; undo it after each test."""
    with mock.patch.object(sentry_celery_beat, "_get_monitor_config", sdk_get_monitor_config):
        yield


def test_sentry_disabled_without_dsn() -> None:
    # Tests run without SENTRY_DSN.
    assert settings.SENTRY_ENABLED is False
    assert sentry_sdk.get_client().is_active() is False


def test_init_skipped_for_empty_dsn() -> None:
    with mock.patch("sentry_sdk.init") as init:
        assert init_sentry(dsn="", **init_kwargs()) is False
    init.assert_not_called()
    assert sentry_celery_beat._get_monitor_config is sdk_get_monitor_config  # pyright: ignore[reportPrivateUsage]


def test_init_options() -> None:
    with mock.patch("sentry_sdk.init") as init, mock.patch("sentry_sdk.get_global_scope") as global_scope:
        assert init_sentry(dsn="https://key@sentry.example.com/1", **init_kwargs()) is True
    options = init.call_args.kwargs
    assert options["dsn"] == "https://key@sentry.example.com/1"
    assert options["environment"] == "alpha"
    assert options["release"] == "v1.2.3"
    assert "send_default_pii" not in options
    assert "data_collection" not in options
    strawberry = next(i for i in options["integrations"] if isinstance(i, StrawberryIntegration))
    assert strawberry.async_execution is True
    global_scope.return_value.set_tag.assert_called_once_with("app_type", "worker")
    celery = next(i for i in options["integrations"] if isinstance(i, CeleryIntegration))
    assert celery.monitor_beat_tasks is True


def test_crons_off_leaves_monitor_config_alone() -> None:
    with mock.patch("sentry_sdk.init") as init, mock.patch("sentry_sdk.get_global_scope"):
        init_sentry(dsn="https://key@sentry.example.com/1", **init_kwargs(monitor_beat_tasks=False))
    assert sentry_celery_beat._get_monitor_config is sdk_get_monitor_config  # pyright: ignore[reportPrivateUsage]
    celery = next(i for i in init.call_args.kwargs["integrations"] if isinstance(i, CeleryIntegration))
    assert celery.monitor_beat_tasks is False


def test_empty_release_lets_sdk_decide() -> None:
    with mock.patch("sentry_sdk.init") as init, mock.patch("sentry_sdk.get_global_scope"):
        init_sentry(dsn="https://key@sentry.example.com/1", **init_kwargs(release=""))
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
def test_traces_sampler_drops_health_probes(sampling_context: dict[str, typing.Any], rate: float) -> None:
    with mock.patch("sentry_sdk.init") as init, mock.patch("sentry_sdk.get_global_scope"):
        init_sentry(dsn="https://key@sentry.example.com/1", **init_kwargs())
    traces_sampler = init.call_args.kwargs["traces_sampler"]
    assert traces_sampler(sampling_context) == rate


def test_no_default_pii() -> None:
    with capture_sentry():
        assert sentry_sdk.get_client().should_send_default_pii() is False
