import json
import typing

import httpx
import pytest
import sentry_sdk
from django.test import override_settings

from apps.helix import fake, writer
from apps.helix.pyhelix_writer import PyhelixHelixWriter
from apps.helix.writer import HelixBusyError, HelixTooLargeError, HelixWriteError, WriteEntity, encode_line
from main.testing import capture_sentry

ENTITIES: list[WriteEntity] = [
    {"id": 7, "fields": {"pcode": "NPL01", "hawk_processing_needed": False, "hawk_version": 1}, "preconditions": {"h": "a"}},
    {"id": 8, "fields": {"pcode": "NPL02", "hawk_processing_needed": False, "hawk_version": 1}, "preconditions": {"h": "b"}},
]

# A module constant, so no test frame holds it in a local variable.
CANARY_PASSWORD = "pw-7f3a9c-do-not-leak"

LOGIN_OK = {"data": {"login": {"ok": True, "captchaRequired": False, "errors": None, "result": {"id": "1"}}}}
PERMISSION_DENIED = {
    "data": {"triggerHulkBulkEdit": None},
    "errors": [{"message": "You do not have permission to perform this action."}],
}


def edit_response(ok: bool = True, errors: typing.Any = None, bulk_import_id: str = "41") -> dict[str, typing.Any]:
    result = {"id": bulk_import_id, "status": "PENDING"} if ok else None
    return {"data": {"triggerHulkBulkEdit": {"ok": ok, "errors": errors, "result": result}}}


class FakeHelix:
    """httpx transport that answers login and bulk-edit requests from queued responses and records them."""

    def __init__(self, *edit_responses: dict[str, typing.Any] | httpx.Response) -> None:
        self.edit_responses = list(edit_responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers["content-type"].startswith("application/json"):
            return httpx.Response(200, json=LOGIN_OK)
        response = self.edit_responses.pop(0)
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

    def operations(self) -> list[str]:
        return [
            "login" if request.headers["content-type"].startswith("application/json") else "edit"
            for request in self.requests
        ]


def make_writer(helix: FakeHelix) -> PyhelixHelixWriter:
    return PyhelixHelixWriter(
        base_domain="https://helix.example.org/",
        email="hawk@example.org",
        password="secret",
        transport=httpx.MockTransport(helix),
    )


def multipart_parts(request: httpx.Request) -> dict[str, bytes]:
    """Body parts of a multipart request by form field name."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    parts: dict[str, bytes] = {}
    for chunk in request.content.split(b"--" + boundary)[1:-1]:
        headers, _, body = chunk.removeprefix(b"\r\n").removesuffix(b"\r\n").partition(b"\r\n\r\n")
        name = headers.split(b'name="')[1].split(b'"')[0].decode()
        parts[name] = body
    return parts


class TestPyhelixHelixWriter:
    def test_logs_in_then_uploads_the_entities_as_jsonl(self) -> None:
        helix = FakeHelix(edit_response(bulk_import_id="41"))

        bulk_import_id = make_writer(helix).write("fill_pcode", "hawk:fill_pcode:flush:2026-12-04T10:00:00Z", ENTITIES)

        assert bulk_import_id == 41
        login, edit = helix.requests
        assert str(login.url) == "https://helix.example.org/graphql"
        assert json.loads(login.content)["variables"] == {"input": {"email": "hawk@example.org", "password": "secret"}}
        assert str(edit.url) == "https://helix.example.org/graphql"
        parts = multipart_parts(edit)
        operations = json.loads(parts["operations"])
        assert "triggerHulkBulkEdit(data: $data)" in operations["query"]
        assert "result { id status }" in " ".join(operations["query"].split())
        assert operations["variables"] == {
            "data": {"name": "hawk:fill_pcode:flush:2026-12-04T10:00:00Z", "triggerAction": "FILL_PCODE", "editFile": None},
        }
        assert json.loads(parts["map"]) == {"0": ["variables.data.editFile"]}
        assert [json.loads(line) for line in parts["0"].decode().splitlines()] == [
            {
                "id": 7,
                "fields": {"pcode": "NPL01", "hawk_processing_needed": False, "hawk_version": 1},
                "preconditions": {"h": "a"},
            },
            {
                "id": 8,
                "fields": {"pcode": "NPL02", "hawk_processing_needed": False, "hawk_version": 1},
                "preconditions": {"h": "b"},
            },
        ]

    def test_logs_in_once_per_writer(self) -> None:
        helix = FakeHelix(edit_response(), edit_response())
        helix_writer = make_writer(helix)

        helix_writer.write("fill_pcode", "a", ENTITIES)
        helix_writer.write("fill_pcode", "b", ENTITIES)

        assert helix.operations() == ["login", "edit", "edit"]

    def test_logs_in_again_once_on_an_auth_error(self) -> None:
        helix = FakeHelix(PERMISSION_DENIED, edit_response(bulk_import_id="42"))
        helix_writer = make_writer(helix)

        assert helix_writer.write("fill_pcode", "a", ENTITIES) == 42
        assert helix.operations() == ["login", "edit", "login", "edit"]

    def test_a_second_auth_error_is_a_write_error(self) -> None:
        helix = FakeHelix(PERMISSION_DENIED, httpx.Response(403))

        with pytest.raises(HelixWriteError, match="403"):
            make_writer(helix).write("fill_pcode", "a", ENTITIES)
        assert helix.operations() == ["login", "edit", "login", "edit"]

    def test_another_active_import_is_busy(self) -> None:
        errors = [{"field": "nonFieldErrors", "messages": "Another hulk bulk import is already pending or in progress."}]
        helix = FakeHelix(edit_response(ok=False, errors=errors))

        with pytest.raises(HelixBusyError):
            make_writer(helix).write("fill_pcode", "a", ENTITIES)

    def test_a_file_over_helix_size_limit_is_too_large(self) -> None:
        errors = [
            {
                "field": "editFile",
                "messages": "Edit file is 10485761 bytes, over the limit of 10485760 bytes (HULK_BULK_EDIT_MAX_BYTES).",
            },
        ]
        helix = FakeHelix(edit_response(ok=False, errors=errors))

        with pytest.raises(HelixTooLargeError, match="HULK_BULK_EDIT_MAX_BYTES"):
            make_writer(helix).write("fill_pcode", "a", ENTITIES)

    def test_a_request_a_proxy_refuses_as_too_large_is_too_large(self) -> None:
        helix = FakeHelix(httpx.Response(413, text="Request Entity Too Large"))

        with pytest.raises(HelixTooLargeError, match="413"):
            make_writer(helix).write("fill_pcode", "a", ENTITIES)

    def test_non_ascii_text_is_sent_as_utf8(self) -> None:
        entity: WriteEntity = {
            "id": 9,
            "fields": {"event_narrative_hawk": "Inondations à Gonaïves, 洪水"},
            "preconditions": {},
        }
        helix = FakeHelix(edit_response())

        make_writer(helix).write("fill_event_narrative", "a", [entity])

        line = '{"id":9,"fields":{"event_narrative_hawk":"Inondations à Gonaïves, 洪水"},"preconditions":{}}\n'.encode()
        assert multipart_parts(helix.requests[1])["0"] == line

    @pytest.mark.parametrize(
        "response",
        [
            edit_response(ok=False, errors=[{"field": "editFile", "messages": "Invalid line 3"}]),
            {"data": None, "errors": [{"message": "Unknown argument triggerAction"}]},
            httpx.Response(502, text="Bad gateway"),
            httpx.Response(200, text="<html>Maintenance</html>"),
        ],
    )
    def test_other_failures_are_write_errors(self, response: dict[str, typing.Any] | httpx.Response) -> None:
        with pytest.raises(HelixWriteError) as exc_info:
            make_writer(FakeHelix(response)).write("fill_pcode", "a", ENTITIES)
        assert not isinstance(exc_info.value, (HelixBusyError, HelixTooLargeError))

    @pytest.mark.parametrize(
        "response",
        [
            edit_response(bulk_import_id="not a number"),
            {"data": {"triggerHulkBulkEdit": {"ok": True, "errors": None, "result": None}}},
            {"data": {"triggerHulkBulkEdit": {"ok": True, "errors": None}}},
            {"data": {"triggerHulkBulkEdit": {"ok": True, "errors": None, "result": {"status": "PENDING"}}}},
            {"data": {"triggerHulkBulkEdit": ["ok"]}},
            {"data": ["triggerHulkBulkEdit"]},
            ["data"],
            httpx.Response(200, json=None),
        ],
    )
    def test_a_malformed_edit_response_is_a_write_error(self, response: typing.Any) -> None:
        with pytest.raises(HelixWriteError) as exc_info:
            make_writer(FakeHelix(response)).write("fill_pcode", "a", ENTITIES)
        assert not isinstance(exc_info.value, HelixBusyError)

    @pytest.mark.parametrize(
        "login_response",
        [
            httpx.Response(200, json=["login"]),
            httpx.Response(200, json={"data": ["login"]}),
            httpx.Response(200, json={"data": {"login": "ok"}}),
            httpx.Response(200, json={"data": {"login": {"ok": False}}, "errors": "not a list"}),
            httpx.Response(200, text="<html>"),
            httpx.Response(500, text="error"),
            httpx.ConnectError("refused"),
        ],
    )
    def test_no_sentry_event_of_a_failed_login_holds_the_password(self, login_response: typing.Any) -> None:
        def transport(request: httpx.Request) -> httpx.Response:
            if isinstance(login_response, Exception):
                raise login_response
            return login_response

        helix_writer = PyhelixHelixWriter(
            base_domain="https://helix.example.org",
            email="e",
            password=CANARY_PASSWORD,
            transport=httpx.MockTransport(transport),
        )
        with capture_sentry() as envelopes:
            with pytest.raises(Exception) as exc_info:  # noqa: PT011  # any exception the writer lets out
                helix_writer.write("fill_pcode", "a", ENTITIES)
            sentry_sdk.capture_exception(exc_info.value)
            sentry_sdk.flush()

        assert type(exc_info.value) is HelixWriteError
        payloads = [item.payload.get_bytes() for envelope in envelopes for item in envelope.items]
        assert any(b"HelixWriteError" in payload for payload in payloads)
        assert not any(CANARY_PASSWORD.encode() in payload for payload in payloads)

    def test_a_failed_login_is_a_write_error(self) -> None:
        def transport(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": {"login": {"ok": False, "errors": [{"messages": "Invalid"}]}}})

        helix_writer = PyhelixHelixWriter(
            base_domain="https://helix.example.org", email="e", password="p", transport=httpx.MockTransport(transport)
        )
        with pytest.raises(HelixWriteError, match="login"):
            helix_writer.write("fill_pcode", "a", ENTITIES)

    def test_a_network_error_is_a_write_error(self) -> None:
        def transport(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        helix_writer = PyhelixHelixWriter(
            base_domain="https://helix.example.org", email="e", password="p", transport=httpx.MockTransport(transport)
        )
        with pytest.raises(HelixWriteError, match="refused"):
            helix_writer.write("fill_pcode", "a", ENTITIES)


class TestEncodeLine:
    def test_a_line_is_compact_utf8_json_with_a_newline(self) -> None:
        entity: WriteEntity = {"id": 9, "fields": {"event_narrative_hawk": "à 洪"}, "preconditions": {"hawk_hash": "h"}}

        line = encode_line(entity)

        assert line == '{"id":9,"fields":{"event_narrative_hawk":"à 洪"},"preconditions":{"hawk_hash":"h"}}\n'.encode()
        # 83 characters: "à" takes 2 bytes and "洪" 3.
        assert len(line) == 86


class TestFakeHelixWriter:
    def setup_method(self) -> None:
        fake.reset()

    def teardown_method(self) -> None:
        fake.reset()

    def test_records_calls_and_returns_increasing_ids(self) -> None:
        helix_writer = fake.FakeHelixWriter()

        first = helix_writer.write("fill_pcode", "a", ENTITIES)
        second = helix_writer.write("fill_event_narrative", "b", ENTITIES[:1])

        assert second == first + 1
        assert fake.calls() == [
            fake.FakeCall(trigger_action="fill_pcode", name="a", entities=ENTITIES, bulk_import_id=first),
            fake.FakeCall(trigger_action="fill_event_narrative", name="b", entities=ENTITIES[:1], bulk_import_id=second),
        ]

    def test_keeps_only_the_latest_50_calls(self) -> None:
        helix_writer = fake.FakeHelixWriter()

        ids = [helix_writer.write("fill_pcode", str(index), ENTITIES) for index in range(60)]

        assert [call.bulk_import_id for call in fake.calls()] == ids[10:]

    def test_raises_queued_errors_in_order(self) -> None:
        helix_writer = fake.FakeHelixWriter()
        fake.raise_next(HelixBusyError("busy"), HelixWriteError("down"))

        with pytest.raises(HelixBusyError):
            helix_writer.write("fill_pcode", "a", ENTITIES)
        with pytest.raises(HelixWriteError):
            helix_writer.write("fill_pcode", "a", ENTITIES)
        helix_writer.write("fill_pcode", "a", ENTITIES)

        assert len(fake.calls()) == 1


class TestGetWriter:
    def test_fake_by_default(self) -> None:
        assert isinstance(writer.get_writer(), fake.FakeHelixWriter)

    @override_settings(
        HAWK_HELIX_WRITER="pyhelix",
        HELIX_BASE_DOMAIN="https://helix.example.org",
        HELIX_EMAIL="hawk@example.org",
        HELIX_PASSWORD="secret",
    )
    def test_pyhelix_writer_is_kept_per_process(self) -> None:
        helix_writer = writer.get_writer()
        assert isinstance(helix_writer, PyhelixHelixWriter)
        assert writer.get_writer() is helix_writer
