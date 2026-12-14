"""Error bodies of the REST API, as django-ninja writes them. Routes declare them so `openapi.json` lists them."""

import typing

from ninja import Schema
from pydantic import Field


class ErrorDetail(Schema):
    """400 (body is not JSON), 401 (missing or unknown bearer token) and 429 (background queue full)."""

    detail: str


class ValidationErrorItem(Schema):
    """One pydantic validation error."""

    type: str = Field(description="pydantic error type, for example `missing` or `too_short`")
    loc: list[str | int] = Field(description="Path to the invalid value, starting with `body`")
    msg: str
    ctx: dict[str, typing.Any] | None = Field(default=None, description="Error parameters, when the type has any")


class ValidationErrors(Schema):
    """422: the request body does not match the route's schema."""

    detail: list[ValidationErrorItem]


UNAUTHORIZED: dict[int, type[Schema]] = {401: ErrorDetail}
INVALID_BODY: dict[int, type[Schema]] = {400: ErrorDetail, 422: ValidationErrors}
