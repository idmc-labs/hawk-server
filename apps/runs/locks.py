"""Postgres session advisory locks held on a dedicated connection.

A lock key is one bigint or two int4 values, the two key spaces of pg_advisory_lock. Entity
locks are `(EntityType.lock_code, entity_id)`; process-wide locks use one bigint, listed below.

AdvisoryLockConnection opens its own psycopg connection, outside Django's connection handling,
so its session (and every lock it holds) ends when the process dies or the network drops: TCP
keepalives on both ends detect a dead peer within about a minute. The checks (`is_locked`,
`locked_key_pairs`) run on Django's connection and read pg_locks, so they answer correctly
even after the lock connection is gone.
"""

import logging
import typing

import psycopg
from django.db import connection

if typing.TYPE_CHECKING:
    import types
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

# One-bigint keys. Keep them distinct; each names one process-wide lock. The one-key space does
# not overlap the two-key entity locks.
PUSH_LOCK_KEY = 4_815_162_342
"""pg_advisory_xact_lock that serializes pushes (apps.runs.push)."""

CLAIM_LOCK_KEY = 4_815_162_343
"""pg_advisory_xact_lock that serializes queue claims, so per-job concurrency counts stay exact."""

WRITEBACK_LOCK_KEY = 4_815_162_344
"""Session lock held during every Helix write (apps.runs.writeback): one write in flight per deployment."""

# TCP keepalives of the lock connection, on both ends: first probe after 30 s idle, then every
# 10 s, dead after 3 unanswered probes. The client end (libpq) detects a lost server; the server
# end detects a vanished worker and ends its session, which releases the worker's locks.
_KEEPALIVE_IDLE, _KEEPALIVE_INTERVAL, _KEEPALIVE_COUNT = 30, 10, 3
KEEPALIVE_OPTIONS: dict[str, typing.Any] = {
    "keepalives": 1,
    "keepalives_idle": _KEEPALIVE_IDLE,
    "keepalives_interval": _KEEPALIVE_INTERVAL,
    "keepalives_count": _KEEPALIVE_COUNT,
}
SERVER_KEEPALIVE_OPTIONS = (
    f"-c tcp_keepalives_idle={_KEEPALIVE_IDLE} -c tcp_keepalives_interval={_KEEPALIVE_INTERVAL} "
    f"-c tcp_keepalives_count={_KEEPALIVE_COUNT}"
)

APPLICATION_NAME = "hawk-advisory-locks"

# Django's own connection arguments, which psycopg.connect does not take.
_DJANGO_ONLY_PARAMS = ("cursor_factory", "context")

_UINT32 = 0xFFFFFFFF


class AdvisoryLockConnection:
    """A dedicated, unpooled connection to the default database that holds session advisory locks.

    Use as a context manager. The connection opens on the first lock operation, so a block that
    takes no lock opens none; leaving the block releases every lock and closes the connection.
    """

    def __init__(self) -> None:
        self._connection: psycopg.Connection[typing.Any] | None = None
        self._pid = 0
        self._closed = False

    def __enter__(self) -> typing.Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        self.close()

    @property
    def _conn(self) -> psycopg.Connection[typing.Any]:
        if self._closed:
            raise RuntimeError("AdvisoryLockConnection is closed")
        if self._connection is None:
            params = {
                key: value for key, value in connection.get_connection_params().items() if key not in _DJANGO_ONLY_PARAMS
            }
            options = f"{params.get('options', '')} {SERVER_KEEPALIVE_OPTIONS}".strip()
            conninfo: dict[str, typing.Any] = {
                **params,
                **KEEPALIVE_OPTIONS,
                "options": options,
                "application_name": APPLICATION_NAME,
            }
            self._connection = psycopg.connect(**conninfo, autocommit=True)
            self._pid = self._connection.info.backend_pid
        return self._connection

    @property
    def pid(self) -> int:
        """Backend pid of the session, as pg_locks shows it; 0 before the connection opens. Kept after it is lost."""
        return self._pid

    def try_lock(self, *key: int) -> bool:
        """Take the lock `key` without waiting. False when another session holds it."""
        query = (
            "SELECT pg_try_advisory_lock(%s::bigint)"
            if _key_size(key) == 1
            else "SELECT pg_try_advisory_lock(%s::int4, %s::int4)"
        )
        row = self._conn.execute(query, key).fetchone()
        return bool(row and row[0])

    def unlock(self, *key: int) -> bool:
        """Release the lock `key`. False when this session did not hold it or the connection is lost."""
        try:
            query = (
                "SELECT pg_advisory_unlock(%s::bigint)"
                if _key_size(key) == 1
                else "SELECT pg_advisory_unlock(%s::int4, %s::int4)"
            )
            row = self._conn.execute(query, key).fetchone()
        except psycopg.Error:
            logger.warning("Could not release advisory lock %s: the lock connection is lost", key, exc_info=True)
            return False
        return bool(row and row[0])

    def unlock_pairs(self, keys: Iterable[tuple[int, int]]) -> None:
        """Release the two-int4 locks `keys` in one query. Logs, and does nothing, when the connection is lost."""
        pairs = list(keys)
        if not pairs:
            return
        try:
            self._conn.execute(
                "SELECT pg_advisory_unlock(key1, key2) FROM unnest(%s::int4[], %s::int4[]) AS keys(key1, key2)",
                [[key1 for key1, _ in pairs], [key2 for _, key2 in pairs]],
            )
        except psycopg.Error:
            logger.warning("Could not release %s advisory locks: the lock connection is lost", len(pairs), exc_info=True)

    def close(self) -> None:
        """Release every lock of the session, then close the connection. Later lock operations raise RuntimeError.

        The server ends a closed session asynchronously; releasing first makes the locks free
        as soon as this returns.
        """
        if self._connection is not None:
            try:
                self._connection.execute("SELECT pg_advisory_unlock_all()")
            except psycopg.Error:
                logger.info("Could not release the advisory locks before closing: the lock connection is lost")
            try:
                self._connection.close()
            except psycopg.Error:
                logger.warning("Closing the advisory lock connection failed", exc_info=True)
            self._connection = None
        self._closed = True


def is_locked(*key: int, pid: int | None = None) -> bool:
    """Whether a session (the one with backend `pid`, if given) holds the lock `key` in this database."""
    classid, objid, objsubid = _pg_locks_columns(key)
    sql = f"""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE {_ADVISORY_IN_THIS_DATABASE}
              AND classid = %s::bigint::oid AND objid = %s::bigint::oid AND objsubid = %s
              {"AND pid = %s" if pid is not None else ""}
        )
    """
    params: list[int] = [classid, objid, objsubid] if pid is None else [classid, objid, objsubid, pid]
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    return bool(row and row[0])


def locked_key_pairs(pid: int | None = None) -> set[tuple[int, int]]:
    """Every two-int4 advisory lock held in this database (by the session with backend `pid`, if given), as (key1, key2)."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT classid::bigint, objid::bigint FROM pg_locks
            WHERE {_ADVISORY_IN_THIS_DATABASE} AND objsubid = 2
            {"AND pid = %s" if pid is not None else ""}
            """,
            [] if pid is None else [pid],
        )
        return {(_to_int4(classid), _to_int4(objid)) for classid, objid in cursor.fetchall()}


_ADVISORY_IN_THIS_DATABASE = """
    locktype = 'advisory' AND granted
    AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
"""


def _key_size(key: tuple[int, ...]) -> int:
    if len(key) not in (1, 2):
        raise ValueError(f"An advisory lock key is one bigint or two int4 values, got {key!r}")
    return len(key)


def _pg_locks_columns(key: tuple[int, ...]) -> tuple[int, int, int]:
    """pg_locks (classid, objid, objsubid) of an advisory lock key."""
    if _key_size(key) == 1:
        return (key[0] >> 32) & _UINT32, key[0] & _UINT32, 1
    return key[0] & _UINT32, key[1] & _UINT32, 2


def _to_int4(value: int) -> int:
    return value - 2**32 if value >= 2**31 else value
