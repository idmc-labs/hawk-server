from django.db import connection

from apps.runs import locks
from main.testing import TestCase


def terminate_backend(pid: int) -> None:
    """End a Postgres session, as a lost network connection or a killed worker does."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])


class AdvisoryLockConnectionTest(TestCase):
    def test_two_key_lock_is_exclusive_and_visible_until_unlocked(self) -> None:
        with locks.AdvisoryLockConnection() as first, locks.AdvisoryLockConnection() as second:
            assert first.try_lock(2, 41) is True
            assert second.try_lock(2, 41) is False
            assert locks.is_locked(2, 41)
            assert locks.is_locked(2, 41, pid=first.pid)
            assert not locks.is_locked(2, 41, pid=second.pid)
            assert not locks.is_locked(1, 41)

            assert first.unlock(2, 41) is True
            assert not locks.is_locked(2, 41)
            assert second.try_lock(2, 41) is True

    def test_one_key_lock(self) -> None:
        key = 2**40 + 7
        with locks.AdvisoryLockConnection() as first, locks.AdvisoryLockConnection() as second:
            assert first.try_lock(key) is True
            assert second.try_lock(key) is False
            assert locks.is_locked(key, pid=first.pid)
            assert not locks.is_locked(7)

    def test_closing_the_connection_releases_its_locks(self) -> None:
        with locks.AdvisoryLockConnection() as holder:
            holder.try_lock(3, 9)
        assert not locks.is_locked(3, 9)

    def test_unlock_after_the_connection_is_lost_returns_false(self) -> None:
        with locks.AdvisoryLockConnection() as holder:
            holder.try_lock(3, 10)
            terminate_backend(holder.pid)
            assert not locks.is_locked(3, 10)
            assert holder.unlock(3, 10) is False

    def test_locked_two_key_pairs(self) -> None:
        with locks.AdvisoryLockConnection() as holder:
            holder.try_lock(1, 5)
            holder.try_lock(2, 6)
            holder.try_lock(99)
            assert {(1, 5), (2, 6)} <= locks.locked_key_pairs()
            assert (0, 99) not in locks.locked_key_pairs()

    def test_the_server_drops_a_vanished_peer_within_about_a_minute(self) -> None:
        with locks.AdvisoryLockConnection() as holder:
            holder.try_lock(3, 11)
            conn = holder._conn  # pyright: ignore[reportPrivateUsage]
            settings = {
                name: conn.execute(f"SHOW {name}").fetchone()[0]  # pyright: ignore[reportOptionalSubscript]
                for name in ("tcp_keepalives_idle", "tcp_keepalives_interval", "tcp_keepalives_count")
            }
        assert settings == {"tcp_keepalives_idle": "30", "tcp_keepalives_interval": "10", "tcp_keepalives_count": "3"}
