import io
import logging
import re
import threading
import typing

import pytest

from main.logging import log_extra
from main.testing import capture_sentry

if typing.TYPE_CHECKING:
    from collections.abc import Iterator

    from sentry_sdk.envelope import Envelope

    from main.sentry import SentryTag

# A tag name SentryTag does not define, so the test does not depend on the project's tags.
TEST_TAG = typing.cast("SentryTag", "test_tag")

LINE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} (?P<thread>\S+)/INFO apps\.test: (?P<rest>.*)$")


@pytest.fixture
def console() -> Iterator[io.StringIO]:
    """The console handler that LOGGING attaches to `apps`, writing to a buffer."""
    handler = next(h for h in logging.getLogger("apps").handlers if isinstance(h, logging.StreamHandler))
    stream = io.StringIO()
    previous = handler.setStream(stream)
    yield stream
    handler.setStream(previous)


def _lines(stream: io.StringIO) -> list[re.Match[str]]:
    lines = stream.getvalue().splitlines()
    matches = [match for line in lines if (match := LINE.match(line))]
    assert len(matches) == len(lines), stream.getvalue()
    return matches


def _events(envelopes: list[Envelope]) -> list[dict[str, typing.Any]]:
    return [dict(event) for envelope in envelopes if (event := envelope.get_event())]


def test_line_without_context(console: io.StringIO) -> None:
    logging.getLogger("apps.test").info("Plain %s", "message")
    [line] = _lines(console)
    assert line["thread"] == "M"
    assert line["rest"] == "Plain message"


def test_line_with_context(console: io.StringIO) -> None:
    logging.getLogger("apps.test").info("Counted", extra=log_extra({"count": 3}))
    [line] = _lines(console)
    assert line["rest"] == "Counted - EXTRA:{'count': 3}"


def test_line_names_other_threads(console: io.StringIO) -> None:
    thread = threading.Thread(target=logging.getLogger("apps.test").info, args=("From a thread",), name="sync-1")
    thread.start()
    thread.join()
    [line] = _lines(console)
    assert line["thread"] == "sync-1"


def test_log_extra_without_tags() -> None:
    assert log_extra({"a": 1}) == {"context": {"a": 1}}


def test_error_reaches_sentry_with_tags_and_context() -> None:
    with capture_sentry() as envelopes:
        logging.getLogger("apps.test").error(
            "Sync failed",
            extra=log_extra({"row": 7}, sentry_tags={TEST_TAG: 7}),
        )
    [event] = _events(envelopes)
    assert event["logentry"]["formatted"] == "Sync failed"
    assert event["tags"] == {"app_type": "test", "test_tag": "7"}
    assert event["extra"]["context"] == {"row": 7}
    assert not any(key.startswith("_") or key == "tags" for key in event["extra"])


def test_error_without_tags_keeps_scope_tags() -> None:
    with capture_sentry() as envelopes:
        logging.getLogger("apps.test").error("No tags")
    [event] = _events(envelopes)
    assert event["tags"] == {"app_type": "test"}
