import typing

from apps.api_clients.models import ApiClient
from main.testing import TestCase

TOKEN = "helix-test-token"


class JobsApiTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        ApiClient.create(name="helix", token=TOKEN)

    def test_lists_job_versions_by_trigger_action(self) -> None:
        response = self.client.get("/api/v1/jobs/", headers={"Authorization": f"Bearer {TOKEN}"})
        assert response.status_code == 200
        assert response.json() == {
            "fill_pcode": {"version": 1},
            "fill_event_narrative": {"version": 1},
            "fill_public_figure_analysis": {"version": 1},
        }

    def test_needs_a_token(self) -> None:
        assert self.client.get("/api/v1/jobs/").status_code == 401
