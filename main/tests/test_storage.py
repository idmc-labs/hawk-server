import urllib.error
import urllib.parse
import urllib.request
import uuid

import pytest
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.test import SimpleTestCase

from main.storages import S3Storage


def fetch(storage: S3Storage, url: str) -> tuple[int, bytes]:
    """GET `url` without credentials, as a browser does.

    The public endpoint (http://localhost:8333 in compose) is not reachable from inside
    the container, so a URL on it goes to `endpoint_url` with the public host in the
    Host header. SigV4 signs the host, so the signature stays valid.
    """
    target = urllib.parse.urlsplit(url)
    headers = {}
    if storage.public_endpoint_url and storage.endpoint_url and url.startswith(storage.public_endpoint_url):
        internal = urllib.parse.urlsplit(storage.endpoint_url)
        headers["Host"] = target.netloc
        target = target._replace(scheme=internal.scheme, netloc=internal.netloc)
    request = urllib.request.Request(urllib.parse.urlunsplit(target), headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


@pytest.mark.skipif(not settings.AWS_S3_ENABLED, reason="AWS_S3_ENABLED is false")
class S3StorageTest(SimpleTestCase):
    """Runs against the S3 server in AWS_S3_ENDPOINT_URL (SeaweedFS in compose and CI)."""

    def test_media_is_private_and_served_through_presigned_urls(self) -> None:
        storage = storages["default"]
        assert isinstance(storage, S3Storage)
        name = storage.save(f"tests/{uuid.uuid4().hex}.txt", ContentFile(b"media content"))
        try:
            assert storage.exists(name)
            url = storage.url(name)
            if storage.public_endpoint_url:
                assert url.startswith(f"{storage.public_endpoint_url}/{storage.bucket_name}/")
            assert "X-Amz-Signature=" in url
            assert fetch(storage, url) == (200, b"media content")
            assert fetch(storage, url.split("?")[0])[0] == 403
        finally:
            storage.delete(name)

    def test_static_urls_are_unsigned(self) -> None:
        storage = storages["staticfiles"]
        assert isinstance(storage, S3Storage)
        url = storage.url("admin/css/base.css")
        assert url.endswith(f"/{storage.bucket_name}/admin/css/base.css")
        assert "?" not in url
