"""HelixWriter over Helix's GraphQL API (HAWK_HELIX_WRITER=pyhelix).

Targets the expected bulk-edit mutation of Helix task A3.1.1, described in docs/helix-contract.md;
Helix does not have it yet. Requests take the shape pyhelix uses (email and password `login`
mutation on a cookie session, then a graphene-file-upload multipart request), with httpx directly,
until pyhelix ships the mutation and replaces this module.

The mutation: `triggerHulkBulkEdit(data: {name, triggerAction, editFile})` returns
`{ok errors result {id status}}`. `editFile` is JSONL, one `{"id", "fields", "preconditions"}`
object per line. `triggerAction` is the Hawk trigger action upper-cased (`FILL_PCODE`).
"""

import json
import logging
import typing

import httpx

from apps.helix.writer import HelixBusyError, HelixTooLargeError, HelixWriteError, WriteEntity, encode_line

logger = logging.getLogger(__name__)

LOGIN_MUTATION = """
mutation hawkLogin($input: LoginInputType!) {
  login(data: $input) { ok captchaRequired errors result { id } }
}
"""

BULK_EDIT_MUTATION = """
mutation hawkTriggerHulkBulkEdit($data: HulkBulkEditInputType!) {
  triggerHulkBulkEdit(data: $data) { ok errors result { id status } }
}
"""

# Helix's permission error, also returned for a session that has expired.
_AUTH_ERROR_MESSAGE = "You do not have permission to perform this action"
# Part of Helix's error when another HULK import is pending or in progress.
_BUSY_MESSAGE = "already pending or in progress"
# Named in Helix's error when the edit file is over its size limit.
_TOO_LARGE_MESSAGE = "HULK_BULK_EDIT_MAX_BYTES"

TIMEOUT = httpx.Timeout(10.0, read=120.0)


class _AuthError(HelixWriteError):
    pass


class PyhelixHelixWriter:
    def __init__(
        self,
        *,
        base_domain: str,
        email: str,
        password: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.graphql_url = f"{base_domain.rstrip('/')}/graphql"
        self._email = email
        self._password = password
        self._client = httpx.Client(transport=transport, timeout=TIMEOUT)
        self._logged_in = False

    def write(self, trigger_action: str, name: str, entities: list[WriteEntity]) -> int:
        """Log in on first use, and once more when Helix answers with an auth error."""
        if not self._logged_in:
            self._login()
        try:
            return self._bulk_edit(trigger_action, name, entities)
        except _AuthError:
            logger.info("Helix session rejected; logging in again")
            self._login()
            try:
                return self._bulk_edit(trigger_action, name, entities)
            except _AuthError as exc:
                raise HelixWriteError(str(exc)) from exc

    def _login(self) -> None:
        self._logged_in = False
        body = self._body(self._send_login())
        result = _get(body, "data", "login")
        if not isinstance(result, dict) or result.get("ok") is not True:
            errors = result.get("errors") if isinstance(result, dict) else None
            raise HelixWriteError(f"Helix login failed: {errors or body.get('errors')}")
        self._logged_in = True

    def _send_login(self) -> httpx.Response:
        """POST the login mutation.

        Sentry records the local variables of every frame in a traceback. The credentials exist
        only in the request this call builds, never in a local variable, and a failed request
        raises HelixWriteError without the httpx exception (whose frames hold the request) as
        cause or context.
        """
        try:
            return self._client.post(self.graphql_url, json=_login_request(self._email, self._password))
        except httpx.HTTPError as exc:
            message = f"Helix login request failed: {type(exc).__name__}: {exc}"
        raise HelixWriteError(message) from None

    def _bulk_edit(self, trigger_action: str, name: str, entities: list[WriteEntity]) -> int:
        operations = {
            "query": BULK_EDIT_MUTATION,
            "variables": {"data": {"name": name, "triggerAction": trigger_action.upper(), "editFile": None}},
        }
        edit_file = b"".join(encode_line(entity) for entity in entities)
        body = self._body(
            self._send(
                data={"operations": json.dumps(operations), "map": json.dumps({"0": ["variables.data.editFile"]})},
                files={"0": (f"{name}.jsonl", edit_file, "application/x-jsonlines")},
            ),
        )
        result = _get(body, "data", "triggerHulkBulkEdit")
        if body.get("errors") or not isinstance(result, dict):
            raise HelixWriteError(f"triggerHulkBulkEdit failed: {body.get('errors')}")
        if result.get("ok") is not True:
            errors = json.dumps(result.get("errors"))
            if _BUSY_MESSAGE in errors:
                raise HelixBusyError(errors)
            if _TOO_LARGE_MESSAGE in errors:
                raise HelixTooLargeError(errors)
            raise HelixWriteError(f"triggerHulkBulkEdit rejected: {errors}")
        return _bulk_import_id(_get(result, "result", "id"))

    def _send(self, **request: typing.Any) -> httpx.Response:
        """POST to the GraphQL endpoint. A failed request raises HelixWriteError."""
        try:
            return self._client.post(self.graphql_url, **request)
        except httpx.HTTPError as exc:
            message = f"Helix request failed: {type(exc).__name__}: {exc}"
        raise HelixWriteError(message) from None

    @staticmethod
    def _body(response: httpx.Response) -> dict[str, typing.Any]:
        """The JSON object of a GraphQL response.

        Auth failures raise _AuthError, HTTP 413 (from Helix or a proxy in front of it)
        HelixTooLargeError, anything else HelixWriteError.
        """
        if response.status_code in (401, 403):
            raise _AuthError(f"Helix HTTP {response.status_code}")
        if response.status_code == httpx.codes.REQUEST_ENTITY_TOO_LARGE:
            raise HelixTooLargeError(f"Helix HTTP 413: {response.text[:500]!r}")
        if response.status_code >= 400:
            raise HelixWriteError(f"Helix HTTP {response.status_code}: {response.text[:500]!r}")
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise HelixWriteError(f"Helix answered with something other than a JSON object: {response.text[:500]!r}")
        if _AUTH_ERROR_MESSAGE in json.dumps(body.get("errors")):
            raise _AuthError(f"Helix permission error: {body['errors']}")
        return body


def _login_request(email: str, password: str) -> dict[str, typing.Any]:
    return {"query": LOGIN_MUTATION, "variables": {"input": {"email": email, "password": password}}}


def _get(value: typing.Any, *keys: str) -> typing.Any:
    """`value[key1][key2]...`, or None when a level is missing or not a JSON object."""
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _bulk_import_id(value: typing.Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    raise HelixWriteError(f"triggerHulkBulkEdit returned no valid bulk import id: {value!r}")
