import json
import typing

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase as BaseTestCase
from django.test import override_settings

from main.graphql.schema import UPLOAD_PREFLIGHT_HEADER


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
