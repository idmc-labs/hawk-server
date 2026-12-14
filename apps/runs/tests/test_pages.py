import datetime as dt
import io
import re
import typing
from unittest import mock

import pytest
from django.core.cache import cache as django_cache
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.utils import timezone

from apps.api_clients.models import ApiClient
from apps.jobs.base import JobQueue
from apps.jobs.fill_event_narrative import FILL_EVENT_NARRATIVE
from apps.jobs.fill_pcode import FILL_PCODE
from apps.jobs.fill_public_figure_analysis import FILL_PUBLIC_FIGURE_ANALYSIS
from apps.runs import cache, writeback
from apps.runs.models import EntityRequestCount, JobResultCache, Run, RunEntity
from apps.runs.push import PushedEntity, push_entities
from apps.users.models import User
from main.testing import TestCase

if typing.TYPE_CHECKING:
    from apps.jobs.registry import AnyJob


RUN_LINK = re.compile(r'href="/runs/[0-9a-f-]{36}/"')


def push(api_client: ApiClient, job: AnyJob, *entity_ids: int, queue: JobQueue = JobQueue.BACKGROUND) -> Run:
    entities = [PushedEntity(id=entity_id, preconditions={}, input={}) for entity_id in entity_ids]
    return push_entities(job, api_client, queue, entities)


def set_status(run: Run, entity_id: int, status: RunEntity.Status, **fields: typing.Any) -> None:
    RunEntity.objects.filter(run=run, entity_id=entity_id).update(status=status, **fields)


class PagesTestCase(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.api_client = ApiClient.create(name="helix", token="token")
        cls.staff = User.objects.create_user(email="staff@example.org", password="pw", is_staff=True)
        cls.user = User.objects.create_user(email="user@example.org", password="pw")


class AccessTest(PagesTestCase):
    def test_pages_need_a_staff_login(self) -> None:
        run = push(self.api_client, FILL_PCODE, 1)
        for path in ("/runs/", f"/runs/{run.public_id}/", "/status/"):
            with self.subTest(path=path, user="anonymous"):
                response = self.client.get(path)
                assert response.status_code == 302
                assert response["Location"] == f"/admin/login/?next={path}"
            with self.subTest(path=path, user="not staff"):
                self.client.force_login(self.user)
                response = self.client.get(path)
                assert response.status_code == 302
                assert response["Location"].startswith("/admin/login/")
                self.client.logout()
            with self.subTest(path=path, user="staff"):
                self.client.force_login(self.staff)
                assert self.client.get(path).status_code == 200
                self.client.logout()


class RunPagesTest(PagesTestCase):
    @typing.override
    def setUp(self) -> None:
        self.client.force_login(self.staff)

    def test_run_list_shows_each_run_with_counts_per_status(self) -> None:
        run = push(self.api_client, FILL_PCODE, 1, 2, 3)
        set_status(run, 3, RunEntity.Status.FAILED)
        push(self.api_client, FILL_PUBLIC_FIGURE_ANALYSIS, 9, queue=JobQueue.PRIORITY)

        response = self.client.get("/runs/")

        table = response.content.decode().split("<tbody>")[1]
        assert table.index("fill_public_figure_analysis") < table.index("fill_pcode")  # newest first
        self.assertContains(response, f'href="/runs/{run.public_id}/"')
        self.assertContains(response, "helix")
        self.assertContains(response, '<td class="num queued">2</td>', html=False)
        self.assertContains(response, '<td class="num failed">1</td>', html=False)

    def test_run_list_is_paginated(self) -> None:
        for entity_id in range(51):
            push(self.api_client, FILL_PCODE, entity_id)

        assert len(RUN_LINK.findall(self.client.get("/runs/").content.decode())) == 50
        page_two = self.client.get("/runs/?page=2")
        assert len(RUN_LINK.findall(page_two.content.decode())) == 1
        self.assertContains(page_two, "Page 2 of 2")

    def test_run_page_url_is_the_run_url(self) -> None:
        run = push(self.api_client, FILL_PCODE, 1)
        assert run.url.endswith(f"/runs/{run.public_id}/")
        assert self.client.get(f"/runs/{run.public_id}/").status_code == 200
        assert self.client.get("/runs/00000000-0000-0000-0000-000000000000/").status_code == 404

    def test_run_page_shows_each_entity(self) -> None:
        old = push(self.api_client, FILL_PCODE, 1, 2, 3)
        set_status(old, 1, RunEntity.Status.SENT, bulk_import_id=812, job_version=4, cache_hit=True, attempts=1)
        set_status(old, 3, RunEntity.Status.FAILED, failure_reason="no admin area", attempts=2)
        new = push(self.api_client, FILL_PCODE, 2)  # supersedes entity 2 of the old run

        response = self.client.get(f"/runs/{old.public_id}/")

        self.assertContains(response, "fill_pcode")
        self.assertContains(response, "Figure location 1")
        self.assertContains(response, "812")
        self.assertContains(response, "no admin area")
        self.assertContains(response, f'href="/runs/{new.public_id}/#entity-')
        # Entity 2 was requested twice, by both runs.
        self.assertContains(response, '<td class="num" title="Requests">2</td>', html=False)
        self.assertContains(response, "Accepted")

    def test_run_page_filters_entities_by_status(self) -> None:
        run = push(self.api_client, FILL_PCODE, 1, 2)
        set_status(run, 2, RunEntity.Status.FAILED, failure_reason="no admin area")

        response = self.client.get(f"/runs/{run.public_id}/?status=failed")

        self.assertContains(response, "Figure location 2")
        self.assertNotContains(response, "Figure location 1")
        assert self.client.get(f"/runs/{run.public_id}/?status=bogus").status_code == 200


class FindByHelixIdTest(PagesTestCase):
    @typing.override
    def setUp(self) -> None:
        self.client.force_login(self.staff)
        self.pcode = push(self.api_client, FILL_PCODE, 5, 6)
        self.narrative = push(self.api_client, FILL_EVENT_NARRATIVE, 5)
        self.other = push(self.api_client, FILL_PCODE, 7)

    def run_links(self, path: str) -> list[str]:
        return re.findall(r'href="/runs/([0-9a-f-]{36})/', self.client.get(path).content.decode())

    def test_run_list_has_a_search_form(self) -> None:
        response = self.client.get("/runs/")

        self.assertContains(response, '<input type="number" name="helix_id"', html=False)
        self.assertContains(response, '<select name="job"', html=False)
        for job in (FILL_PCODE, FILL_EVENT_NARRATIVE, FILL_PUBLIC_FIGURE_ANALYSIS):
            self.assertContains(response, f'<option value="{job.name}">{job.name}</option>', html=True)
        self.assertContains(response, "A Helix id matches any entity type; pick a job to narrow it.")

    def test_run_list_shows_only_runs_with_the_helix_id(self) -> None:
        assert self.run_links("/runs/?helix_id=5") == [str(self.narrative.public_id), str(self.pcode.public_id)]

    def test_runs_link_to_the_entity_with_the_helix_id(self) -> None:
        response = self.client.get("/runs/?helix_id=7")

        self.assertContains(response, f'href="/runs/{self.other.public_id}/?helix_id=7"', html=False)

    def test_a_job_narrows_the_runs(self) -> None:
        assert self.run_links("/runs/?helix_id=5&job=fill_pcode") == [str(self.pcode.public_id)]
        assert self.run_links("/runs/?job=fill_event_narrative") == [str(self.narrative.public_id)]

    def test_no_run_with_the_helix_id(self) -> None:
        response = self.client.get("/runs/?helix_id=99")

        assert self.run_links("/runs/?helix_id=99") == []
        self.assertContains(response, "No runs match.")

    def test_an_invalid_filter_is_ignored_with_a_message(self) -> None:
        for query in ("helix_id=abc", "helix_id=2147483648", "helix_id=0", "job=bogus"):
            with self.subTest(query=query):
                response = self.client.get(f"/runs/?{query}")

                assert response.status_code == 200
                assert len(self.run_links(f"/runs/?{query}")) == 3
                self.assertContains(response, "filter is ignored")

    def test_paging_keeps_the_filter(self) -> None:
        for _ in range(50):
            push(self.api_client, FILL_PCODE, 5)

        response = self.client.get("/runs/?helix_id=5&job=fill_pcode")

        self.assertContains(response, 'href="?helix_id=5&amp;job=fill_pcode&amp;page=2"', html=False)
        assert len(self.run_links("/runs/?helix_id=5&job=fill_pcode&page=2")) == 1

    def test_run_page_shows_only_the_entity_with_the_helix_id(self) -> None:
        response = self.client.get(f"/runs/{self.pcode.public_id}/?helix_id=6")

        self.assertContains(response, "Figure location 6")
        self.assertNotContains(response, "Figure location 5")
        self.assertContains(response, '<span class="queued">2 queued</span>', html=False)  # the whole run
        self.assertContains(response, '<a href="?helix_id=6&amp;status=queued">queued (1)</a>', html=False)

    def test_run_page_ignores_an_invalid_helix_id_with_a_message(self) -> None:
        response = self.client.get(f"/runs/{self.pcode.public_id}/?helix_id=abc")

        assert response.status_code == 200
        self.assertContains(response, "Figure location 5")
        self.assertContains(response, "Figure location 6")
        self.assertContains(response, "filter is ignored")

    def test_filtered_pages_need_a_staff_login(self) -> None:
        self.client.logout()
        for path in ("/runs/?helix_id=5", f"/runs/{self.pcode.public_id}/?helix_id=5"):
            with self.subTest(path=path):
                response = self.client.get(path)
                assert response.status_code == 302
                assert response["Location"].startswith("/admin/login/")


@override_settings(HAWK_BACKGROUND_QUEUE_LIMIT=10, HAWK_READY_MAX_AGE_HOURS=24)
class StatusPageTest(PagesTestCase):
    @typing.override
    def setUp(self) -> None:
        django_cache.clear()
        self.client.force_login(self.staff)

    def test_queue_and_job_counts(self) -> None:
        pcode = push(self.api_client, FILL_PCODE, 1, 2, 3)
        set_status(pcode, 3, RunEntity.Status.PROCESSING, claim_id="11111111-1111-1111-1111-111111111111")
        push(self.api_client, FILL_EVENT_NARRATIVE, 4)
        push(self.api_client, FILL_PUBLIC_FIGURE_ANALYSIS, 5, queue=JobQueue.PRIORITY)

        response = self.client.get("/status/")

        # Background: 3 queued of a limit of 10.
        self.assertContains(response, "3 of 10 queued (30%)")
        self.assertContains(response, 'style="width: 30%"', html=False)
        # fill_pcode: 2 queued, 1 processing, 1 batch running of concurrency 2, current version.
        self.assertContains(
            response,
            f'<tr><th scope="row">fill_pcode</th><td class="num">2</td><td class="num">1</td><td class="num">0</td>'
            f'<td class="num">1 / 2</td><td class="num">{FILL_PCODE.version}</td></tr>',
            html=True,
        )

    def test_storage_sizes(self) -> None:
        response = self.client.get("/status/")

        for table in (
            "runs_run",
            "runs_runentity",
            "runs_jobresultcache",
            "runs_entityrequestcount",
            "api_clients_apiclient",
        ):
            self.assertContains(response, table)
        self.assertContains(response, "Database")

    def test_oldest_ready_age_and_last_flush(self) -> None:
        run = push(self.api_client, FILL_PCODE, 1)
        set_status(run, 1, RunEntity.Status.READY, ready_at=timezone.now() - dt.timedelta(hours=3))
        flushed_at = timezone.now() - dt.timedelta(minutes=2)
        with mock.patch("django.utils.timezone.now", return_value=flushed_at):
            writeback.flush()

        response = self.client.get("/status/")

        self.assertContains(response, "Last flush")
        self.assertContains(response, "ok, 1 written")
        set_status(run, 1, RunEntity.Status.READY, ready_at=timezone.now() - dt.timedelta(hours=3, seconds=30))
        response = self.client.get("/status/")
        self.assertContains(response, "3\xa0hours")
        self.assertContains(response, "fails after 24 hours")

    @override_settings(HAWK_WRITEBACK_MAX_BYTES=8_000_000)
    def test_size_cap_configured_or_learned(self) -> None:
        response = self.client.get("/status/")
        self.assertContains(
            response,
            '<dd>8000000 bytes <span class="muted">(HAWK_WRITEBACK_MAX_BYTES)</span></dd>',
            html=True,
        )

        django_cache.set(writeback.LEARNED_MAX_BYTES_CACHE_KEY, 1000)
        response = self.client.get("/status/")
        self.assertContains(
            response,
            '<dd>1000 bytes <span class="alert">'
            "(learned from a Helix refusal; HAWK_WRITEBACK_MAX_BYTES is 8000000)</span></dd>",
            html=True,
        )

    def test_a_flush_with_rows_failed_as_too_large(self) -> None:
        run = push(self.api_client, FILL_PCODE, 1)
        set_status(run, 1, RunEntity.Status.READY, ready_at=timezone.now(), output={"pcode": "P" * 100})
        with override_settings(HAWK_WRITEBACK_MAX_BYTES=10), self.assertLogs("apps.runs.writeback", "ERROR"):
            writeback.flush()

        response = self.client.get("/status/")

        self.assertContains(response, "partial: 1 failed as too large, 0 written")

    def test_no_ready_rows_and_no_flush_yet(self) -> None:
        response = self.client.get("/status/")
        self.assertContains(response, "No entity is waiting for its write-back")
        self.assertContains(response, "No flush recorded")


class PurgeRunsTest(PagesTestCase):
    @typing.override
    def setUp(self) -> None:
        old = timezone.now() - dt.timedelta(days=40)
        self.done = push(self.api_client, FILL_PCODE, 1, 2)
        set_status(self.done, 1, RunEntity.Status.SENT)
        set_status(self.done, 2, RunEntity.Status.FAILED)
        self.waiting = push(self.api_client, FILL_PCODE, 3, 4)
        set_status(self.waiting, 3, RunEntity.Status.SENT)
        set_status(self.waiting, 4, RunEntity.Status.READY)
        Run.objects.filter(pk__in=[self.done.pk, self.waiting.pk]).update(created_at=old)
        self.recent = push(self.api_client, FILL_PCODE, 1)  # supersedes nothing: entity 1 is sent
        set_status(self.recent, 1, RunEntity.Status.SENT)
        cache.store(FILL_PCODE, 1, {"key": {"pcode": "P"}})

    def purge(self, *args: str) -> str:
        out = io.StringIO()
        call_command("purge_runs", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_counts_and_deletes_nothing(self) -> None:
        output = self.purge("--older-than-days", "30", "--dry-run")

        assert output == "Would delete 1 runs and 2 entities older than 30 days.\n"
        assert Run.objects.count() == 3

    def test_deletes_old_runs_whose_entities_are_all_finished(self) -> None:
        request_counts = list(EntityRequestCount.objects.values_list("entity_id", "count"))

        output = self.purge("--older-than-days", "30")

        assert output == "Deleted 1 runs and 2 entities older than 30 days.\n"
        assert set(Run.objects.values_list("pk", flat=True)) == {self.waiting.pk, self.recent.pk}
        assert not RunEntity.objects.filter(run_id=self.done.pk).exists()
        assert list(EntityRequestCount.objects.values_list("entity_id", "count")) == request_counts
        assert JobResultCache.objects.count() == 1

    def test_the_age_is_required(self) -> None:
        with pytest.raises(CommandError, match="older-than-days"):
            call_command("purge_runs")
