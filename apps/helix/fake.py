"""In-memory HelixWriter (HAWK_HELIX_WRITER=fake): records each write and never calls Helix.

The record lives in module state of the process that wrote, keeps the latest MAX_CALLS writes, and
is for tests and local development. `raise_next` makes the next writes fail.
"""

import collections
import dataclasses
import itertools
import logging
import typing

if typing.TYPE_CHECKING:
    from apps.helix.writer import HelixWriteError, WriteEntity

logger = logging.getLogger(__name__)

MAX_CALLS = 50


@dataclasses.dataclass(frozen=True)
class FakeCall:
    trigger_action: str
    name: str
    entities: list[WriteEntity]
    bulk_import_id: int


_calls: collections.deque[FakeCall] = collections.deque(maxlen=MAX_CALLS)
_errors: collections.deque[HelixWriteError] = collections.deque()
_ids = itertools.count(1)


def calls() -> list[FakeCall]:
    """Writes recorded in this process, oldest first."""
    return list(_calls)


def raise_next(*errors: HelixWriteError) -> None:
    """Make the next writes raise `errors`, one per write, in order. A write that raises is not recorded."""
    _errors.extend(errors)


def reset() -> None:
    """Forget recorded writes and queued errors."""
    _calls.clear()
    _errors.clear()


class FakeHelixWriter:
    def write(self, trigger_action: str, name: str, entities: list[WriteEntity]) -> int:
        if _errors:
            raise _errors.popleft()
        bulk_import_id = next(_ids)
        _calls.append(FakeCall(trigger_action=trigger_action, name=name, entities=entities, bulk_import_id=bulk_import_id))
        logger.info("Fake Helix write %s: %s %s entities (%s)", bulk_import_id, trigger_action, len(entities), name)
        return bulk_import_id
