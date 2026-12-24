import os
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

if not os.environ.get("DATABASE_URL"):
    raise SystemExit("DATABASE_URL is missing: postgresql://user:password@host:5432/database")
pool = ConnectionPool(
    os.environ["DATABASE_URL"], min_size=1, max_size=8, open=False,
    check=ConnectionPool.check_connection, kwargs={"row_factory": dict_row},
)


def migrate() -> None:
    with pool.connection() as conn:
        conn.execute(Path(__file__).with_name("schema.sql").read_text("utf-8"))


def query(sql: str, *params) -> list[dict]:
    with pool.connection() as conn:
        cursor = conn.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def one(sql: str, *params) -> dict | None:
    rows = query(sql, *params)
    return rows[0] if rows else None
