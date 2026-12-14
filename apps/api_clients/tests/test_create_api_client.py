import io
import os
from unittest import mock

import pytest
from django.core.management import CommandError, call_command

from apps.api_clients.models import ApiClient, hash_token
from main.testing import TestCase


def _run(*args: str, env: dict[str, str] | None = None) -> str:
    out = io.StringIO()
    with mock.patch.dict(os.environ, env or {}):
        call_command("create_api_client", *args, stdout=out)
    return out.getvalue()


class CreateApiClientTest(TestCase):
    def test_creates_client_from_env_token_without_printing_it(self) -> None:
        output = _run("--name", "helix", "--token-env", "HELIX_TOKEN", env={"HELIX_TOKEN": "s3cret-token"})
        client = ApiClient.objects.get(name="helix")
        assert client.token_sha256 == hash_token("s3cret-token")
        assert client.active
        assert "s3cret-token" not in output

    def test_same_token_again_is_a_no_op(self) -> None:
        _run("--name", "helix", "--token-env", "HELIX_TOKEN", env={"HELIX_TOKEN": "s3cret-token"})
        _run("--name", "helix", "--token-env", "HELIX_TOKEN", env={"HELIX_TOKEN": "s3cret-token"})
        assert ApiClient.objects.filter(name="helix").count() == 1

    def test_different_token_for_existing_client_fails(self) -> None:
        _run("--name", "helix", "--token-env", "HELIX_TOKEN", env={"HELIX_TOKEN": "s3cret-token"})
        with pytest.raises(CommandError, match="different token"):
            _run("--name", "helix", "--token-env", "HELIX_TOKEN", env={"HELIX_TOKEN": "other-token"})
        assert ApiClient.objects.get(name="helix").token_sha256 == hash_token("s3cret-token")

    def test_without_token_env_generates_and_prints_token_once(self) -> None:
        output = _run("--name", "helix")
        client = ApiClient.objects.get(name="helix")
        [token] = [line.split(": ", 1)[1] for line in output.splitlines() if line.startswith("Token: ")]
        assert len(token) >= 40
        assert client.token_sha256 == hash_token(token)

    def test_without_token_env_for_existing_client_fails(self) -> None:
        _run("--name", "helix")
        with pytest.raises(CommandError, match="different token"):
            _run("--name", "helix")

    def test_empty_token_env_fails(self) -> None:
        with pytest.raises(CommandError, match="HELIX_TOKEN"):
            _run("--name", "helix", "--token-env", "HELIX_TOKEN", env={"HELIX_TOKEN": ""})
        assert not ApiClient.objects.exists()
