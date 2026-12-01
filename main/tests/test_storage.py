import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from unittest import mock

import pytest
from botocore.exceptions import NoCredentialsError
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.test import SimpleTestCase

from main.storages import S3Storage
from main.testing import settings_from_env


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


def head_bucket(storage: S3Storage) -> None:
    """HeadBucket through the storage's own client, as `wait_for_resources --s3` does."""
    meta = storage.connection.meta
    assert meta is not None
    meta.client.head_bucket(Bucket=storage.bucket_name)


@pytest.mark.parametrize("key", [None, ""])
def test_unset_keys_reach_the_storages_as_none(key: str | None) -> None:
    """Unset or empty keys leave the credentials to boto3's default chain (EKS Pod Identity on AWS)."""
    s3_settings = settings_from_env(
        AWS_S3_ENABLED="true",
        AWS_S3_MEDIA_BUCKET_NAME="media",
        AWS_S3_STATIC_BUCKET_NAME="static",
        AWS_S3_ACCESS_KEY_ID=key,
        AWS_S3_SECRET_ACCESS_KEY=key,
    )
    for alias in ("default", "staticfiles"):
        options = s3_settings["STORAGES"][alias]["OPTIONS"]
        assert (options["access_key"], options["secret_key"]) == (None, None)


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

    def test_storage_without_keys_uses_the_boto3_default_credential_chain(self) -> None:
        """The env provider of the chain stands in for EKS Pod Identity, a later provider in the same chain."""
        options = settings.STORAGES["default"]["OPTIONS"]
        chain = {"AWS_ACCESS_KEY_ID": options["access_key"], "AWS_SECRET_ACCESS_KEY": options["secret_key"]}
        with mock.patch.dict(os.environ, chain):
            storage = S3Storage(**{**options, "access_key": None, "secret_key": None})
            head_bucket(storage)

    def test_storage_without_keys_or_credential_source_fails(self) -> None:
        """No fallback to AWS_S3_ACCESS_KEY_ID, which stays set in the environment here."""
        options = settings.STORAGES["default"]["OPTIONS"]
        with mock.patch.dict(os.environ, {"AWS_EC2_METADATA_DISABLED": "true"}):
            os.environ.pop("AWS_ACCESS_KEY_ID", None)
            os.environ.pop("AWS_SECRET_ACCESS_KEY", None)
            storage = S3Storage(**{**options, "access_key": None, "secret_key": None})
            with pytest.raises(NoCredentialsError):
                head_bucket(storage)
