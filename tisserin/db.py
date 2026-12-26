import hashlib
import logging
import os
import threading
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

if not os.environ.get("DATABASE_URL"):
    raise SystemExit("DATABASE_URL is missing: postgresql://user:password@host:5432/database")
log = logging.getLogger("tisserin.db")
# max_size stays above the threads of an engine that deal: each needs a second connection for an instant.
pool = ConnectionPool(
    os.environ["DATABASE_URL"], min_size=1, max_size=5, open=False,
    check=ConnectionPool.check_connection, kwargs={"row_factory": dict_row},
)


def migrate() -> None:
    """Once for each version of the schema, whoever starts first: the others are at work, and must not be stopped."""
    schema = Path(__file__).with_name("schema.sql").read_text("utf-8")
    version = hashlib.sha256(schema.encode()).hexdigest()
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(7474)")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version text NOT NULL)")
        if not conn.execute("SELECT 1 FROM schema_version WHERE version = %s", (version,)).fetchone():
            conn.execute(schema)
            conn.execute("DELETE FROM schema_version")
            conn.execute("INSERT INTO schema_version VALUES (%s)", (version,))


def query(sql: str, *params) -> list[dict]:
    with pool.connection() as conn:
        cursor = conn.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def one(sql: str, *params) -> dict | None:
    rows = query(sql, *params)
    return rows[0] if rows else None


class Bell(threading.Thread):
    """Rings when another process says there is something new. It only saves time: those who wait also look by themselves."""

    def __init__(self, channel: str) -> None:
        super().__init__(name=f"bell-{channel}", daemon=True)
        self.channel, self.count, self.stopping = channel, 0, False
        self.changed = threading.Condition()

    def run(self) -> None:
        while not self.stopping:
            try:
                with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
                    conn.execute(f"LISTEN {self.channel}")
                    self.ring()  # something may have come before
                    while not self.stopping:
                        for _ in conn.notifies(timeout=5, stop_after=1):
                            self.ring()
            except psycopg.Error as error:
                log.warning("database lost, trying again: %s", error)
                threading.Event().wait(2)

    def ring(self) -> None:
        with self.changed:
            self.count += 1
            self.changed.notify_all()

    def wait(self, heard: int, seconds: float) -> None:
        """Until it rings again since count was "heard"."""
        with self.changed:
            self.changed.wait_for(lambda: self.count != heard or self.stopping, seconds)

    def stop(self) -> None:
        self.stopping = True
        self.ring()
