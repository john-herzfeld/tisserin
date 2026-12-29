"""The two queues between the web, the engines and the workers, in the database: what is added to them is saved, or not, together with
the rest. inbox: what happened, for the engines. tasks: what is to be done outside, for the workers.

Nothing else knows how they work: a broker could take their place."""
import json
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from . import config, db
from .i18n import t
from .texts import clean

INBOX, TASKS = "tisserin_inbox", "tisserin_tasks"
MAX_TRIES = 3
# A tool that is restarting: it is asked again, for a while.
RETRY_EVERY, RETRY_FOR = "10 seconds", "10 minutes"
ALIVE = "45 seconds"  # without a word for longer, a process is dead


@dataclass
class Answer:
    status: str = "done"  # done, failed or unreachable: the tool got nothing, it can be asked again
    result: str = ""
    error: str = ""
    url: str = ""


def parse_answer(found: dict) -> Answer:
    """{result, error, status, url}, all optional."""
    values = {k: (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)).replace("\x00", "")
              for k in ("status", "result", "error", "url") if (v := found.get(k)) is not None}
    failed = values.get("status", "done") != "done" or "status" not in values and bool(values.get("error"))
    url = values.get("url", "")
    return Answer("failed" if failed else "done", values.get("result", ""), values.get("error", "") or (t("Stopped") if values.get("status") == "stopped" else t("The tool refused.") if failed else ""),
                  url if url.startswith(("http://", "https://")) else "")


# --- for the engines ------------------------------------------------------------------

def post(conn, kind: str, content: dict, lane: str | None = None) -> None:
    conn.execute("INSERT INTO inbox (kind, lane, content) VALUES (%s, %s, %s)", (kind, lane, Jsonb(clean(content))))
    ring(conn)


def ring(conn) -> None:
    conn.execute("SELECT pg_notify(%s, '')", (INBOX,))


def oldest(conn) -> dict | None:
    """The next thing to deal with, kept until the end of the transaction."""
    return conn.execute("""SELECT * FROM inbox i WHERE NOT EXISTS (SELECT 1 FROM inbox b WHERE b.lane = i.lane AND b.id < i.id)
                           ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()


def begin(message: dict) -> bool:
    """Counted apart, so that it is still known if the engine dies. False: it was begun too many times."""
    return db.one("INSERT INTO tries (id) VALUES (%s) ON CONFLICT (id) DO UPDATE SET n = tries.n + 1 RETURNING n", message["id"])["n"] <= MAX_TRIES


def dealt(conn, message: dict) -> None:
    conn.execute("DELETE FROM inbox WHERE id = %s", (message["id"],))
    conn.execute("DELETE FROM tries WHERE id = %s", (message["id"],))


# --- for the workers ------------------------------------------------------------------

@dataclass
class Task:
    id: str
    tool: str  # agent, action, http, logs, metric, calendar, dbread, dbwrite or dbrows
    name: str
    text: str = ""
    params: dict[str, str] = field(default_factory=dict)
    context: dict[str, str] = field(default_factory=dict)
    run_id: str | None = None

    @property
    def lane(self) -> str:
        return f"run:{self.run_id}" if self.run_id else self.id


def order(conn, task: Task, light: bool, share: str = "") -> None:
    """share: those who share the workers, one task each in turn. A task comes one turn after the last of its share, and a share that had
    nothing to do joins at the current turn."""
    conn.execute("""INSERT INTO tasks (id, run_id, light, share, turn, content) VALUES (%(id)s, %(run)s, %(light)s, %(share)s, greatest(
                        (SELECT max(turn) + 1 FROM tasks WHERE light = %(light)s AND share = %(share)s),
                        (SELECT min(turn) FROM tasks WHERE light = %(light)s AND worker IS NULL), 0), %(content)s) ON CONFLICT DO NOTHING""",
                 dict(id=task.id, run=task.run_id, light=light, share=share, content=Jsonb({"tool": task.tool, "name": task.name, "text": task.text, "params": task.params, "context": task.context})))
    conn.execute("SELECT pg_notify(%s, '')", (TASKS,))


def take(worker: str, light: bool) -> Task | None:
    found = db.one("""UPDATE tasks SET worker = %s, first_at = coalesce(first_at, now()) WHERE id = (
                          SELECT id FROM tasks WHERE worker IS NULL AND light = %s AND retry_at <= now() ORDER BY turn, place LIMIT 1 FOR UPDATE SKIP LOCKED)
                      RETURNING id, run_id::text, content""", worker, light)
    return found and Task(found["id"], run_id=found["run_id"], **found["content"])


def give(worker: str, task: Task, answer: Answer | None) -> None:
    """The end of a task. None: the tool will answer later. A worker believed dead also gives its answer: it may still be of use."""
    with db.pool.connection() as conn:
        if answer and answer.status == "unreachable":
            if conn.execute(f"""UPDATE tasks SET worker = NULL, problem = %s, retry_at = now() + interval '{RETRY_EVERY}'
                                WHERE id = %s AND worker = %s AND NOT cancelled AND first_at > now() - interval '{RETRY_FOR}'""", (answer.error, task.id, worker)).rowcount:
                conn.execute("SELECT pg_notify(%s, '')", (TASKS,))
                return
            answer.status = "failed"
        post(conn, "answer" if answer else "later", {"id": task.id, **(vars(answer) if answer else {})}, task.lane)
        conn.execute("DELETE FROM tasks WHERE id = %s AND (worker = %s OR worker IS NULL)", (task.id, worker))


def cancelled(worker: str) -> list[str]:
    return [row["id"] for row in db.query("SELECT id FROM tasks WHERE worker = %s AND cancelled", worker)]


def cancel(conn, run_ids: list[str]) -> None:
    conn.execute("DELETE FROM tasks WHERE run_id = ANY(%s::uuid[]) AND worker IS NULL", (run_ids,))
    conn.execute("UPDATE tasks SET cancelled = true WHERE run_id = ANY(%s::uuid[])", (run_ids,))
    conn.execute("SELECT pg_notify(%s, '')", (TASKS,))


def beat(process: str, role: str, host: str) -> None:
    db.query("INSERT INTO processes (id, role, host) VALUES (%s, %s, %s) ON CONFLICT (id) DO UPDATE SET beat_at = now()", process, role, host)


def health(conn) -> dict[str, int]:
    """Who is alive, and what they have to do. Short tasks have places of their own: they are not counted."""
    found = conn.execute(f"""SELECT (SELECT count(*) FROM processes WHERE role = 'engine' AND beat_at > now() - interval '{ALIVE}') AS engines,
                                    (SELECT count(*) FROM processes WHERE role = 'worker' AND beat_at > now() - interval '{ALIVE}') AS workers,
                                    (SELECT count(*) FROM tasks WHERE worker IS NOT NULL AND NOT light) AS busy,
                                    (SELECT count(*) FROM tasks WHERE worker IS NULL) AS waiting, (SELECT count(*) FROM inbox) AS inbox""").fetchone()
    return {**found, "places": found["workers"] * config.WORKERS}


def leave(process: str) -> None:
    """A process that ends says so: what it had is given back at once."""
    db.query("DELETE FROM processes WHERE id = %s", process)
    give_back()


def give_back() -> None:
    """What dead workers had. Short tasks are done again; the others may have done half of their work: they fail."""
    with db.pool.connection() as conn:
        conn.execute("DELETE FROM processes WHERE beat_at < now() - interval '1 hour'")
        for task in conn.execute(f"""SELECT id, run_id::text, light FROM tasks WHERE worker IS NOT NULL
                                     AND NOT EXISTS (SELECT 1 FROM processes p WHERE p.id = worker AND beat_at > now() - interval '{ALIVE}')
                                     FOR UPDATE SKIP LOCKED""").fetchall():
            if task["light"]:
                conn.execute("UPDATE tasks SET worker = NULL WHERE id = %s", (task["id"],))
                conn.execute("SELECT pg_notify(%s, '')", (TASKS,))
            else:
                post(conn, "answer", {"id": task["id"], "status": "failed", "error": t("Interrupted by a restart.")}, f"run:{task['run_id']}")
                conn.execute("DELETE FROM tasks WHERE id = %s", (task["id"],))
