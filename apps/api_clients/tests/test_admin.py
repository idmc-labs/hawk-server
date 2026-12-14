import typing

from apps.api_clients.models import ApiClient
from apps.users.models import User
from main.testing import TestCase


class ApiClientAdminTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.admin = User.objects.create_superuser(email="admin@example.com", password="pass-123-word")
        cls.api_client = ApiClient.create(name="helix", token="helix-test-token")

    @typing.override
    def setUp(self) -> None:
        self.client.force_login(self.admin)

    def test_pages_never_show_the_token_hash(self) -> None:
        for url in ("/admin/api_clients/apiclient/", f"/admin/api_clients/apiclient/{self.api_client.pk}/change/"):
            response = self.client.get(url)
            assert response.status_code == 200
            assert "helix" in response.text
            assert self.api_client.token_sha256 not in response.text

    def test_deactivate_action(self) -> None:
        response = self.client.post(
            "/admin/api_clients/apiclient/",
            {"action": "deactivate", "_selected_action": [self.api_client.pk]},
        )
        assert response.status_code == 302
        self.api_client.refresh_from_db()
        assert not self.api_client.active

    def test_clients_are_not_added_in_the_admin(self) -> None:
        assert self.client.get("/admin/api_clients/apiclient/add/").status_code == 403
