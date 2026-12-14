import threading
import time
import typing
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase

from apps.api_clients.models import ApiClient
from apps.jobs.base import JobQueue
from apps.jobs.fill_public_figure_analysis import FILL_PUBLIC_FIGURE_ANALYSIS
from apps.runs import push
from apps.runs.models import RunEntity
from apps.runs.push import PushedEntity, push_entities

if typing.TYPE_CHECKING:
    from apps.jobs.registry import AnyJob

ENTITY = PushedEntity(
    id=1,
    preconditions={"modified_at": "2026-01-02T03:04:05Z", "unrounded_aggregate": 1.5},
    input={
        "iso3": "NPL",
        "year": 2025,
        "cause": "disaster",
        "category": "IDPs",
        "sources": [],
        "source_types": [],
        "hazard_types": [],
        "units": [],
        "household_size_used": False,
    },
)


class ConcurrentPushTest(TransactionTestCase):
    """Pushes in threads, each on its own database connection, so their transactions overlap."""

    def test_concurrent_pushes_of_one_entity_leave_one_queued_row(self) -> None:
        api_client = ApiClient.create(name="helix", token="token")
        first_written = threading.Event()
        count_requests = push._count_requests  # pyright: ignore[reportPrivateUsage]

        def count_then_hold(job: AnyJob, entity_ids: list[int]) -> None:
            count_requests(job, entity_ids)
            if not first_written.is_set():
                first_written.set()
                # Keep the first push's transaction open while the second one runs.
                time.sleep(0.5)

        errors: list[BaseException] = []

        def do_push() -> None:
            try:
                push_entities(FILL_PUBLIC_FIGURE_ANALYSIS, api_client, JobQueue.PRIORITY, [ENTITY])
            except BaseException as exc:  # reported by the assertion below
                errors.append(exc)
            finally:
                connection.close()

        with (
            mock.patch.object(push, "_count_requests", count_then_hold),
            mock.patch("apps.runs.queue.nudge_drain"),
        ):
            first = threading.Thread(target=do_push)
            first.start()
            assert first_written.wait(timeout=10)
            second = threading.Thread(target=do_push)
            second.start()
            first.join(timeout=10)
            second.join(timeout=10)

        assert not errors, errors
        assert list(RunEntity.objects.order_by("pk").values_list("status", flat=True)) == ["superseded", "queued"]
