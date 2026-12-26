"""The databases declared with TISSERIN_DATABASE_<NAME>: reading, writing, and looking for new rows, whatever the server. SQLAlchemy knows how each one speaks.

A reading cannot change anything: the server itself refuses, in a read-only transaction."""
import json
import math
import re
import time
from contextlib import contextmanager
from datetime import date, datetime
from datetime import time as clock
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.engine.reflection import ObjectKind
from sqlalchemy.pool import NullPool

from .config import Database
from .i18n import t
from .texts import MAX_BYTES, SQL, placeholders

SECONDS, MAX_ROWS = 30, 1000
PAUSE = 2  # before new rows are read: one numbered first may be saved last
DRIVERS = {"postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql", "mariadb": "mysql+pymysql"}
# It answers, and does not want us: asking again changes nothing.
REFUSED, REFUSED_CODES = re.compile(r"authentication|does not exist|pg_hba|not permitted", re.I), (1044, 1045, 1049, 1130, 1698)
CURSOR = re.compile(r"(?:\s|--[^\n]*\n|/\*.*?\*/|\()*(?:select|with|values|table)\b", re.I | re.S)


class Unreachable(ValueError):
    """Nothing was asked of it: it can be tried again."""


def reason(error: Exception) -> str:
    """What the server says, without the query and its values."""
    found = getattr(error, "orig", None) or error
    said = found.args[1] if len(found.args) > 1 and isinstance(found.args[0], int) else str(found)
    return str(said).strip()[:1000] or type(found).__name__


@contextmanager
def opened(base: Database, write: bool = False):
    """A connection in a transaction, which is only kept by commit()."""
    is_postgres = base.type == "postgresql"
    # Prepared by Postgres at once: it then refuses several queries in one, such as "COMMIT; DELETE…", which would leave the read-only transaction.
    given = {"connect_timeout": 10, **({"application_name": "tisserin", "prepare_threshold": 0} if is_postgres else {"read_timeout": SECONDS + 5, "write_timeout": SECONDS + 5})}
    engine = sa.create_engine(sa.URL.create(DRIVERS[base.type], base.user or None, base.password or None, base.host, base.port, base.name, base.options), poolclass=NullPool, connect_args=given)
    try:
        try:
            conn = engine.connect()
        except sa.exc.SQLAlchemyError as error:
            code = getattr(error, "orig", None) and error.orig.args and error.orig.args[0]
            raise (ValueError if code in REFUSED_CODES or REFUSED.search(reason(error)) else Unreachable)(reason(error)) from error
        with conn:
            if is_postgres:
                if not write:
                    conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                conn.exec_driver_sql(f"SET LOCAL statement_timeout = {SECONDS * 1000}")
            else:
                conn.exec_driver_sql(f"SET SESSION max_statement_time = {SECONDS}" if conn.dialect.is_mariadb else f"SET SESSION max_execution_time = {SECONDS * 1000}")
                if not write:
                    conn.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")
                    conn.exec_driver_sql("START TRANSACTION READ ONLY")
            yield conn
    except sa.exc.SQLAlchemyError as error:
        raise ValueError(reason(error)) from error
    finally:
        engine.dispose()


def value(found: object) -> object:
    """As JSON has it."""
    if isinstance(found, Decimal):
        return (int(found) if found == found.to_integral_value() else float(found)) if found.is_finite() else None
    if isinstance(found, float):
        return found if math.isfinite(found) else None
    if isinstance(found, str):
        return found.replace("\x00", "")
    if found is None or isinstance(found, (bool, int)):
        return found
    if isinstance(found, dict):
        return {str(key): value(one) for key, one in found.items()}
    if isinstance(found, (list, tuple, set)):
        return [value(one) for one in found]
    if isinstance(found, (datetime, date, clock)):
        return found.isoformat()
    if isinstance(found, (bytes, bytearray, memoryview)):
        try:
            return bytes(found).decode().replace("\x00", "")
        except UnicodeDecodeError:
            return bytes(found).hex()
    return str(found)


def objects(result: sa.CursorResult) -> list[dict]:
    """One for each row. A name used twice gets a number."""
    names: list[str] = []
    for name in result.keys():
        n, wanted = 2, str(name)
        while wanted in names:
            wanted, n = f"{name}_{n}", n + 1
        names.append(wanted)
    return [dict(zip(names, map(value, row))) for row in result.fetchmany(MAX_ROWS + 1)]


def as_json(rows: list[dict]) -> str:
    if len(rows) > MAX_ROWS:
        raise ValueError(t("Over {count} rows: add a LIMIT.", count=MAX_ROWS))
    text = json.dumps(rows, ensure_ascii=False)
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise ValueError(t("Text over 900 kB."))
    return text


def prepared(sql: str, values: dict[str, str]) -> tuple[sa.TextClause, dict[str, str]]:
    """The values go apart from the query: a text cannot become SQL."""
    names = placeholders(sql)
    if missing := [name for name in names if name not in values]:
        raise ValueError(t("Missing: {names}", names=", ".join(missing)))
    query = SQL.sub(lambda m: m[0] if m["name"] else m[0].replace(":", "\\:"), sql.strip().rstrip(";"))
    return sa.text(query), {name: values[name] for name in names}


def read(base: Database, sql: str, values: dict[str, str]) -> str:
    with opened(base) as conn:
        # One row at a time from the server, when it can: a whole table does not fill the memory.
        apart = base.type != "postgresql" or bool(CURSOR.match(sql))
        result = conn.execution_options(stream_results=apart).execute(*prepared(sql, values))
        try:
            return as_json(objects(result) if result.returns_rows else [])
        finally:
            result.close()


def write(base: Database, sql: str, values: dict[str, str]) -> str:
    """How many rows changed, or those the query returns."""
    if not base.write:
        raise ValueError(t("Writing is not allowed in this database."))
    with opened(base, write=True) as conn:
        result = conn.execute(*prepared(sql, values))
        found = as_json(objects(result)) if result.returns_rows else str(max(result.rowcount, 0))
        conn.commit()
        return found


def probe(base: Database) -> None:
    with opened(base) as conn:
        conn.exec_driver_sql("SELECT 1")


# --- new rows ------------------------------------------------------------------------

def tables(base: Database) -> list[dict]:
    """Those that can be watched: with a number that goes up, or else a date. {name, columns: the first is the best}."""
    with opened(base) as conn:
        found, look = [], sa.inspect(conn)
        usual = look.default_schema_name
        schemas = [s for s in look.get_schema_names() if s != "information_schema" and not s.startswith("pg_")] if base.type == "postgresql" else [usual]
        for schema in schemas:
            keys = look.get_multi_pk_constraint(schema=schema, kind=ObjectKind.TABLE)
            for (_, name), columns in look.get_multi_columns(schema=schema, kind=ObjectKind.TABLE).items():
                key = (keys.get((schema, name)) or {}).get("constrained_columns") or []
                number = [c["name"] for c in columns if key == [c["name"]] and isinstance(c["type"], sa.Integer)]
                dates = [c["name"] for c in columns if isinstance(c["type"], sa.DateTime)]
                if number or dates:
                    found.append({"name": name if schema == usual else f"{schema}.{name}", "columns": number or dates})
        return sorted(found, key=lambda one: one["name"])


def split(name: str) -> tuple[str | None, str]:
    schema, dot, rest = name.partition(".")
    return (schema, rest) if dot else (None, name)


def bound(position: object) -> sa.BindParameter:
    return sa.bindparam(None, position, type_=sa.types.NullType())  # the server knows the type of the column


def mark(found: object) -> object:
    """A place in a column, kept as JSON."""
    return found if found is None or isinstance(found, int) else str(found)


def rows_of(name: str, column: str) -> tuple[sa.Select, sa.ColumnClause]:
    schema, name = split(name)
    at = sa.column(column)
    return sa.select(sa.text("*")).select_from(sa.table(name, at, schema=schema)), at


def new_rows(base: Database, name: str, column: str, position: list | None) -> dict:
    """What came after a position: {to, rows, more}. position: None the first time, when only the place is taken; [null] in an empty table."""
    every, at = rows_of(name, column)
    with opened(base) as conn:
        top = every.with_only_columns(sa.func.max(at), maintain_column_froms=True)
        last = mark(conn.execute(top).scalar())
    if position is None or last is None or last == position[0]:
        return {"to": [last] if position is None else position, "rows": "", "more": False}
    time.sleep(PAUSE)
    with opened(base) as conn:
        wanted = every.where(at <= bound(last))
        if position[0] is not None:
            wanted = wanted.where(at > bound(position[0]))
        result = conn.execute(wanted.add_columns(at.label("tisserin_at")).order_by(at).limit(MAX_ROWS + 1))
        names, found = list(result.keys())[:-1], result.fetchall()
    more = len(found) > MAX_ROWS
    if more:  # those of a same date stay together, unless they are too many
        found = [row for row in found if row[-1] != found[-1][-1]] or found[:MAX_ROWS]
    while found:
        text = json.dumps([dict(zip(names, map(value, row))) for row in found], ensure_ascii=False)
        if len(text.encode("utf-8", "replace")) <= MAX_BYTES:
            return {"to": [mark(found[-1][-1])], "rows": text, "more": more}
        if len(found) == 1:
            raise ValueError(t("Text over 900 kB."))
        found, more = found[:len(found) // 2], True
    return {"to": position, "rows": "", "more": False}


def last_row(base: Database, name: str, column: str) -> str | None:
    """To run by hand."""
    with opened(base) as conn:
        every, at = rows_of(name, column)
        found = objects(conn.execute(every.where(at.is_not(None)).order_by(at.desc()).limit(1)))
        return as_json(found) if found else None
