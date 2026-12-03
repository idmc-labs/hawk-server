import contextlib
import json
import os
import runpy
import typing
from pathlib import Path
from unittest import mock

import sentry_sdk
from django.test import TestCase as BaseTestCase
from django.test import override_settings
from sentry_sdk.integrations.celery import beat as sentry_celery_beat
from sentry_sdk.transport import Transport

from main.graphql.schema import UPLOAD_PREFLIGHT_HEADER
from main.sentry import init_sentry, sdk_get_monitor_config

if typing.TYPE_CHECKING:
    from collections.abc import Generator

    from django.core.files.uploadedfile import SimpleUploadedFile
    from sentry_sdk.envelope import Envelope


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    CELERY_TASK_ALWAYS_EAGER=True,
    # Uploads stay in memory; main/tests/test_storage.py covers the S3 storages.
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class TestCase(BaseTestCase):
    """Base test case for the project. Adds GraphQL helpers."""

    def query_check(
        self,
        query: str,
        variables: dict[str, typing.Any] | None = None,
        assert_errors: bool = False,
        files: dict[str, SimpleUploadedFile] | None = None,
    ) -> dict[str, typing.Any]:
        """POST a GraphQL operation and return the JSON body.

        `files` maps a variable path (e.g. `"data.attachment"`) to a file and sends the
        request as a GraphQL multipart upload.
        """
        if files:
            response = self.client.post(
                "/graphql/",
                data={
                    "operations": json.dumps({"query": query, "variables": variables or {}}),
                    "map": json.dumps({str(i): [f"variables.{path}"] for i, path in enumerate(files)}),
                    **{str(i): file for i, file in enumerate(files.values())},
                },
                headers={UPLOAD_PREFLIGHT_HEADER: "true"},
            )
        else:
            response = self.client.post(
                "/graphql/",
                data={"query": query, "variables": variables or {}},
                content_type="application/json",
            )
        assert response.status_code == 200, response.content
        content = response.json()
        if assert_errors:
            assert "errors" in content, content
        else:
            assert "errors" not in content, content
        return content


class _ListTransport(Transport):
    def __init__(self, envelopes: list[Envelope]) -> None:
        super().__init__()
        self.envelopes = envelopes

    @typing.override
    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)


@contextlib.contextmanager
def capture_sentry(**init_sentry_kwargs: typing.Any) -> Generator[list[Envelope]]:
    """Run `init_sentry()` with a transport that appends every envelope to the yielded list.

    Nothing is sent. On exit the SDK is inactive again, as in a process without `SENTRY_DSN`, and
    sentry-sdk's beat monitor config function is restored.
    """
    envelopes: list[Envelope] = []
    sdk_init = sentry_sdk.init

    def init_with_list_transport(**options: typing.Any) -> typing.Any:
        return sdk_init(**options, transport=_ListTransport(envelopes))

    kwargs: dict[str, typing.Any] = {
        "dsn": "https://key@sentry.example.com/1",
        "environment": "test",
        "release": "",
        "app_type": "test",
        "traces_sample_rate": 0.0,
        "monitor_beat_tasks": False,
        "cron_monitor_configs": {},
        **init_sentry_kwargs,
    }
    with (
        mock.patch.object(sentry_celery_beat, "_get_monitor_config", sdk_get_monitor_config),
        mock.patch("sentry_sdk.init", side_effect=init_with_list_transport),
    ):
        init_sentry(**kwargs)
        try:
            yield envelopes
        finally:
            sentry_sdk.get_client().close()
            global_scope = sentry_sdk.get_global_scope()
            global_scope.set_client(None)
            global_scope.remove_tag("app_type")


def settings_from_env(**environ: str | None) -> dict[str, typing.Any]:
    """Run `main/settings.py` again with `environ` applied and return its module globals.

    A `None` value removes the variable. `SENTRY_DSN` is empty during the run, so Sentry is not
    initialized again. `os.environ` is restored on return; the loaded Django settings stay as they are.
    """
    with mock.patch.dict(os.environ, {"SENTRY_DSN": ""}):
        for name, value in environ.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        return runpy.run_path(str(Path(__file__).with_name("settings.py")))
