"""Make sure only one relay sweeps at a time.

Two relays sweeping at the same moment would both find the same due jobs and publish
them twice. A Postgres *advisory lock* is a named mutex the database holds for us:
``pg_try_advisory_xact_lock`` either grants it immediately or returns false, and
releases it automatically when the transaction ends (even if the process is killed).

On SQLite (local default) there is nothing to coordinate, so the sweep always runs.
"""
from contextlib import contextmanager

from django.db import connection, transaction

RELAY_LOCK_KEY = 727001  # arbitrary application-wide constant


@contextmanager
def single_sweeper():
    """Yield True if this process may sweep now, False if another relay is mid-sweep."""
    if connection.vendor != "postgresql":
        yield True
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [RELAY_LOCK_KEY])
            acquired = bool(cursor.fetchone()[0])
        yield acquired
