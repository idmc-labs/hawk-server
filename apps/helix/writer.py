"""Write-back to Helix: the HelixWriter interface and the writer HAWK_HELIX_WRITER selects.

One `write` call is one Helix bulk edit (a HulkBulkImport) of entities of one trigger action.
"""

import functools
import typing

from django.conf import settings


class WriteEntity(typing.TypedDict):
    """One entity of a bulk edit: Helix id, fields to set, and the preconditions Helix checks first."""

    id: int
    fields: dict[str, typing.Any]
    preconditions: dict[str, typing.Any]


class HelixWriteError(Exception):
    """Helix did not accept the bulk edit."""


class HelixBusyError(HelixWriteError):
    """Helix refused the bulk edit because another HULK import is pending or in progress."""


class HelixWriter(typing.Protocol):
    def write(self, trigger_action: str, name: str, entities: list[WriteEntity]) -> int:
        """Start a bulk edit of `entities` for `trigger_action`, labelled `name`. Returns the HulkBulkImport id.

        Raises HelixBusyError when another HULK import is active, HelixWriteError on any other failure.
        """
        ...


def get_writer() -> HelixWriter:
    """The writer HAWK_HELIX_WRITER selects. One instance per process and configuration, so it logs in once."""
    return _writer(
        settings.HAWK_HELIX_WRITER,
        settings.HELIX_BASE_DOMAIN,
        settings.HELIX_EMAIL,
        settings.HELIX_PASSWORD,
    )


@functools.cache
def _writer(kind: str, base_domain: str, email: str, password: str) -> HelixWriter:
    if kind == "pyhelix":
        from apps.helix.pyhelix_writer import PyhelixHelixWriter  # noqa: PLC0415

        return PyhelixHelixWriter(base_domain=base_domain, email=email, password=password)
    from apps.helix.fake import FakeHelixWriter  # noqa: PLC0415

    return FakeHelixWriter()
