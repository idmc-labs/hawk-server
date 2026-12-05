import typing

from django.http import HttpRequest  # noqa: TC002  # django-ninja reads route annotations at runtime
from ninja import NinjaAPI
from ninja.testing import TestClient

from apps.api_clients.auth import ApiTokenAuth
from apps.api_clients.models import ApiClient
from main.testing import TestCase

TOKEN = "helix-test-token"


def _client() -> TestClient:
    api = NinjaAPI(urls_namespace="api-auth-test", auth=ApiTokenAuth())

    @api.get("/whoami/")
    def whoami(request: HttpRequest) -> dict[str, str]:
        client: ApiClient = request.auth  # pyright: ignore[reportAttributeAccessIssue]
        return {"name": client.name}

    return TestClient(api)


class ApiTokenAuthTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.api_client = ApiClient.create(name="helix", token=TOKEN)

    def test_valid_token_authenticates_and_records_last_use(self) -> None:
        assert self.api_client.last_used_at is None
        response = _client().get("/whoami/", headers={"Authorization": f"Bearer {TOKEN}"})
        assert response.status_code == 200
        assert response.json() == {"name": "helix"}
        self.api_client.refresh_from_db()
        assert self.api_client.last_used_at is not None

    def test_missing_or_wrong_token_is_rejected(self) -> None:
        client = _client()
        assert client.get("/whoami/").status_code == 401
        assert client.get("/whoami/", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/whoami/", headers={"Authorization": f"Token {TOKEN}"}).status_code == 401

    def test_inactive_client_is_rejected(self) -> None:
        self.api_client.active = False
        self.api_client.save()
        response = _client().get("/whoami/", headers={"Authorization": f"Bearer {TOKEN}"})
        assert response.status_code == 401

    def test_token_is_stored_as_sha256_only(self) -> None:
        # printf 'helix-test-token' | sha256sum
        expected = "1687e173ece94c91b172889732294c1dfcd8ffe0a837bb661bedc67274e2c6c0"  # gitleaks:allow
        assert self.api_client.token_sha256 == expected
