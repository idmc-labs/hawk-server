import json
import typing
import uuid
from unittest import mock

from django.test import override_settings

from apps.api_clients.models import ApiClient
from apps.runs.models import EntityRequestCount, Run, RunEntity
from main.api_errors import ErrorDetail, ValidationErrors
from main.testing import TestCase

TOKEN = "helix-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def pcode_entity(entity_id: int, lat: float = 27.7) -> dict[str, typing.Any]:
    return {
        "id": entity_id,
        "preconditions": {"hawk_hash": f"hash-{entity_id}"},
        "input": {"lat": lat, "lon": 85.3, "country_code": "NPL"},
    }


def pfa_entity(entity_id: int) -> dict[str, typing.Any]:
    return {
        "id": entity_id,
        "preconditions": {"modified_at": "2026-01-02T03:04:05Z", "unrounded_aggregate": 1234.5},
        "input": {
            "iso3": "NPL",
            "year": 2025,
            "cause": "disaster",
            "category": "IDPs",
            "sources": ["OCHA"],
            "source_types": ["UN"],
            "hazard_types": ["Flood"],
            "units": ["Person"],
            "household_size_used": False,
        },
    }


@override_settings(HAWK_PUBLIC_URL="https://hawk.example.org", HAWK_BACKGROUND_QUEUE_LIMIT=5000)
class PushApiTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.api_client = ApiClient.create(name="helix", token=TOKEN)

    def push(self, slug: str, body: dict[str, typing.Any]) -> typing.Any:
        return self.client.post(f"/api/v1/push/{slug}/", body, content_type="application/json", headers=AUTH)

    def test_push_is_accepted_and_queued(self) -> None:
        with self.captureOnCommitCallbacks(execute=True), mock.patch("apps.runs.queue.nudge_drain") as nudge:
            response = self.push("fill-pcode", {"entities": [pcode_entity(1), pcode_entity(2)]})
        assert response.status_code == 202, response.content
        body = response.json()
        run_id = uuid.UUID(body["run_id"])
        assert body == {"run_id": str(run_id), "run_url": f"https://hawk.example.org/runs/{run_id}/", "accepted": 2}
        nudge.assert_called_once_with()

        run = Run.objects.get(public_id=run_id)
        assert (run.job, run.queue, run.api_client, run.accepted) == ("fill_pcode", "background", self.api_client, 2)
        assert list(
            RunEntity.objects.filter(run=run)
            .order_by("entity_id")
            .values_list("entity_type", "entity_id", "queue", "status", "preconditions", "input"),
        ) == [
            (
                "figure_location",
                1,
                "background",
                "queued",
                {"hawk_hash": "hash-1"},
                {"lat": 27.7, "lon": 85.3, "country_code": "NPL"},
            ),
            (
                "figure_location",
                2,
                "background",
                "queued",
                {"hawk_hash": "hash-2"},
                {"lat": 27.7, "lon": 85.3, "country_code": "NPL"},
            ),
        ]

    def test_every_job_has_a_push_route_with_its_default_queue(self) -> None:
        assert self.push("fill-public-figure-analysis", {"entities": [pfa_entity(5)]}).status_code == 202
        assert (
            self.push("fill-public-figure-analysis", {"queue": "priority", "entities": [pfa_entity(6)]}).status_code == 202
        )
        assert list(RunEntity.objects.order_by("entity_id").values_list("entity_type", "queue")) == [
            ("report", "priority"),
            ("report", "priority"),
        ]
        event = {
            "id": 9,
            "preconditions": {"hawk_hash": "h"},
            "input": {
                "name": "Koshi floods",
                "start_date": "2024-07-01",
                "end_date": "2024-07-20",
                "countries": ["NPL"],
                "cause": "disaster",
            },
        }
        assert self.push("fill-event-narrative", {"entities": [event]}).status_code == 202

    def test_needs_a_token(self) -> None:
        response = self.client.post(
            "/api/v1/push/fill-pcode/", {"entities": [pcode_entity(1)]}, content_type="application/json"
        )
        assert response.status_code == 401
        assert not Run.objects.exists()

    def test_invalid_pushes_are_rejected_without_writes(self) -> None:
        bad_bodies = {
            "queue not allowed for the job": ("fill-pcode", {"queue": "priority", "entities": [pcode_entity(1)]}),
            "no entities": ("fill-pcode", {"entities": []}),
            "duplicate ids": ("fill-pcode", {"entities": [pcode_entity(1), pcode_entity(1, lat=1)]}),
            "id beyond int4": ("fill-pcode", {"entities": [pcode_entity(2**31)]}),
            "unknown input field": (
                "fill-pcode",
                {"entities": [{**pcode_entity(1), "input": {**pcode_entity(1)["input"], "alt": 3}}]},
            ),
            "missing preconditions": ("fill-pcode", {"entities": [{"id": 1, "input": pcode_entity(1)["input"]}]}),
            "over the job's push cap": ("fill-public-figure-analysis", {"entities": [pfa_entity(i) for i in range(1, 102)]}),
        }
        for name, (slug, body) in bad_bodies.items():
            with self.subTest(name):
                assert self.push(slug, body).status_code == 422
        assert not Run.objects.exists()

    def test_values_postgres_json_cannot_store_are_rejected(self) -> None:
        def raw_body(entity: dict[str, typing.Any], marker: str, value: str) -> str:
            return json.dumps({"entities": [entity]}).replace(json.dumps(marker), value)

        pfa = pfa_entity(1)
        bad_bodies = {
            "float overflowing to infinity": (
                "fill-public-figure-analysis",
                raw_body({**pfa, "preconditions": {**pfa["preconditions"], "unrounded_aggregate": "X"}}, "X", "1e400"),
            ),
            "NaN": (
                "fill-public-figure-analysis",
                raw_body({**pfa, "input": {**pfa["input"], "previous_aggregate": "X"}}, "X", "NaN"),
            ),
            "NUL in a string": (
                "fill-pcode",
                json.dumps({"entities": [{**pcode_entity(1), "preconditions": {"hawk_hash": "a\u0000b"}}]}),
            ),
            "NUL in a list item": (
                "fill-public-figure-analysis",
                json.dumps({"entities": [{**pfa, "input": {**pfa["input"], "sources": ["OCHA", "x\u0000"]}}]}),
            ),
        }
        for name, (slug, body) in bad_bodies.items():
            with self.subTest(name):
                response = self.client.post(f"/api/v1/push/{slug}/", body, content_type="application/json", headers=AUTH)
                assert response.status_code == 422, response.content
        assert not Run.objects.exists()

    def test_unknown_job(self) -> None:
        assert self.push("fill-nothing", {"entities": []}).status_code == 404

    def test_new_push_supersedes_queued_rows_of_the_same_entity(self) -> None:
        self.push("fill-pcode", {"entities": [pcode_entity(1), pcode_entity(2)]})
        RunEntity.objects.filter(entity_id=2).update(status=RunEntity.Status.PROCESSING)
        self.push("fill-pcode", {"entities": [pcode_entity(1, lat=10), pcode_entity(2, lat=10), pcode_entity(3)]})

        rows = list(RunEntity.objects.order_by("pk").values_list("entity_id", "status", "superseded_by"))
        new_1 = RunEntity.objects.get(entity_id=1, status="queued").pk
        assert [(entity_id, status) for entity_id, status, _ in rows] == [
            (1, "superseded"),
            (2, "processing"),
            (1, "queued"),
            (2, "queued"),
            (3, "queued"),
        ]
        assert rows[0][2] == new_1
        assert rows[1][2] is None

    def test_request_counts(self) -> None:
        self.push("fill-pcode", {"entities": [pcode_entity(1), pcode_entity(2)]})
        self.push("fill-pcode", {"entities": [pcode_entity(1)]})
        self.push("fill-public-figure-analysis", {"entities": [pfa_entity(1)]})
        assert set(EntityRequestCount.objects.values_list("entity_type", "entity_id", "count")) == {
            ("figure_location", 1, 2),
            ("figure_location", 2, 1),
            ("report", 1, 1),
        }

    @override_settings(HAWK_BACKGROUND_QUEUE_LIMIT=3)
    def test_full_background_queue_refuses_the_whole_push(self) -> None:
        assert self.push("fill-pcode", {"entities": [pcode_entity(1), pcode_entity(2)]}).status_code == 202

        response = self.push("fill-pcode", {"entities": [pcode_entity(3), pcode_entity(4)]})
        assert response.status_code == 429
        assert response.json() == {"detail": "Background queue is full: 2 queued, 2 pushed, limit 3."}
        assert Run.objects.count() == 1
        assert not RunEntity.objects.filter(entity_id__in=[3, 4]).exists()
        assert not EntityRequestCount.objects.filter(entity_id__in=[3, 4]).exists()

        # Rows the push supersedes do not count against the limit.
        assert self.push("fill-pcode", {"entities": [pcode_entity(1), pcode_entity(2), pcode_entity(3)]}).status_code == 202

    @override_settings(HAWK_BACKGROUND_QUEUE_LIMIT=0)
    def test_priority_pushes_are_never_refused_for_capacity(self) -> None:
        assert self.push("fill-public-figure-analysis", {"entities": [pfa_entity(1)]}).status_code == 202


@override_settings(HAWK_PUBLIC_URL="https://hawk.example.org", HAWK_BACKGROUND_QUEUE_LIMIT=0)
class PushErrorBodiesTest(TestCase):
    """Error bodies match the schemas openapi.json declares for them."""

    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        ApiClient.create(name="helix", token=TOKEN)

    def test_error_bodies_validate_against_their_declared_schemas(self) -> None:
        url = "/api/v1/push/fill-pcode/"
        cases = {
            400: self.client.post(url, "{not json", content_type="application/json", headers=AUTH),
            401: self.client.post(url, {"entities": [pcode_entity(1)]}, content_type="application/json"),
            422: self.client.post(url, {"entities": []}, content_type="application/json", headers=AUTH),
            429: self.client.post(url, {"entities": [pcode_entity(1)]}, content_type="application/json", headers=AUTH),
        }
        for status, response in cases.items():
            with self.subTest(status):
                assert response.status_code == status
                schema = ValidationErrors if status == 422 else ErrorDetail
                schema.model_validate(response.json())
