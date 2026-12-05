import datetime as dt
import hashlib

from django.test import override_settings
from django.utils import timezone

from apps.jobs.fill_pcode import FILL_PCODE, FillPcodeInput
from apps.runs import cache
from main.testing import TestCase


def pcode_input(lat: float = 27.7) -> FillPcodeInput:
    return FillPcodeInput(lat=lat, lon=85.3, country_code="NPL")


class CacheKeyTest(TestCase):
    def test_key_is_sha256_of_canonical_json_of_the_cache_key_fields(self) -> None:
        expected = hashlib.sha256(b'{"country_code":"NPL","lat":27.7,"lon":85.3}').hexdigest()
        assert cache.cache_key(FILL_PCODE, pcode_input()) == expected

    def test_key_changes_with_a_cache_key_field(self) -> None:
        assert cache.cache_key(FILL_PCODE, pcode_input(27.7)) != cache.cache_key(FILL_PCODE, pcode_input(27.8))


@override_settings(HAWK_CACHE_TTL_DAYS=30)
class CacheStoreTest(TestCase):
    def test_stored_output_is_found_for_the_same_version_only(self) -> None:
        key = cache.cache_key(FILL_PCODE, pcode_input())
        output = {"pcode": "NP01", "pcode_source": "mock", "pcode_accuracy": "ADM1"}
        cache.store(FILL_PCODE, 3, {key: output})

        assert cache.lookup(FILL_PCODE, 3, [key, "other"]) == {key: output}
        assert cache.lookup(FILL_PCODE, 4, [key]) == {}

    def test_storing_again_replaces_the_output(self) -> None:
        cache.store(FILL_PCODE, 1, {"k": {"pcode": "old"}})
        cache.store(FILL_PCODE, 1, {"k": {"pcode": "new"}})
        assert cache.lookup(FILL_PCODE, 1, ["k"]) == {"k": {"pcode": "new"}}

    def test_expired_outputs_are_not_found_and_are_purged(self) -> None:
        now = timezone.now()
        cache.store(FILL_PCODE, 1, {"old": {"pcode": "old"}}, now=now - dt.timedelta(days=31))
        cache.store(FILL_PCODE, 1, {"fresh": {"pcode": "fresh"}}, now=now - dt.timedelta(days=29))

        assert cache.lookup(FILL_PCODE, 1, ["old", "fresh"]) == {"fresh": {"pcode": "fresh"}}
        assert cache.purge_expired() == 1
        assert cache.lookup(FILL_PCODE, 1, ["old", "fresh"], now=now - dt.timedelta(days=30)) == {
            "fresh": {"pcode": "fresh"},
        }
