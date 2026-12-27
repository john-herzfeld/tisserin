"""What starts the workflows: the times and signals each waits for, and what arrives from outside, put in the inbox of the engines."""
import json
import re
import uuid
from datetime import datetime, timezone

from . import calendars, db, queues, watches
from .config import ALERT
from .graph import ITEMS, ON_TRIGGER, TIMES, Graph, next_time, pick
from .texts import clean

STEP = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}):([A-Za-z0-9-]{1,40}(?:~\d+)?)")


def retime(conn) -> None:
    """The time zone changed: the hours of the workflows are those of the new one."""
    for row in conn.execute("SELECT * FROM triggers WHERE type = ANY(%s) AND next_at IS NOT NULL FOR UPDATE", (list(TIMES),)).fetchall():
        conn.execute("UPDATE triggers SET next_at = %s WHERE workflow_id = %s AND node_id = %s AND value = %s",
                     (next_time(row["type"], row["value"]), row["workflow_id"], row["node_id"], row["value"]))


def sync(conn, workflow_id: int, graph: Graph, enabled: bool) -> None:
    """Aligns the triggers with the graph. An unchanged start keeps its next time (or stays past)."""
    before = {(r["node_id"], r["type"], r["value"]): r["next_at"] for r in conn.execute(
        "DELETE FROM triggers WHERE workflow_id = %s RETURNING *", (workflow_id,))}
    for node, output in graph.sources() if enabled else []:
        if node.type in ("collect", "button", "in") or node.off:
            continue  # started by what reaches it, by a click, by another workflow, or not at all
        kind, value = node.type, output or node.value
        at, now = before.get((node.id, kind, value)), datetime.now(timezone.utc)
        if kind == "event" and (at is None or at > now):  # the same output may now wait for another event
            at = calendars.next_at(conn, node, output, now)
        elif kind in TIMES and (node.id, kind, value) not in before:
            at = next_time(kind, value)
        conn.execute("INSERT INTO triggers (workflow_id, node_id, type, value, next_at) VALUES (%s, %s, %s, %s, %s)",
                     (workflow_id, node.id, kind, value, at))
    watches.follow(conn, workflow_id, [n for n in graph.nodes if n.type == "dbrows" and not n.off] if enabled else [])
    holding = [n for n in graph.nodes if n.type == "collect" and n.value != ITEMS] if enabled else []
    conn.execute("DELETE FROM held WHERE workflow_id = %s AND node_id <> ALL(%s)", (workflow_id, [n.id for n in holding]))
    for node in holding:
        if node.value != ON_TRIGGER and not node.off:  # it waited for a trigger before
            conn.execute("""UPDATE held SET due_at = now() + make_interval(mins => %s)
                            WHERE workflow_id = %s AND node_id = %s AND due_at = 'infinity'""", (node.minutes(), workflow_id, node.id))


def understood(body: object, fields: dict[str, str]) -> dict:
    """The {name: path} read in what an application sent in its own words, and the text that goes to the next node."""
    found = {field: pick(body, path.strip()) for field, path in fields.items()}
    text = found.pop("text", "") or (body if isinstance(body, str) else body.get("text") if isinstance(body, dict) else "")
    text = text if text and isinstance(text, str) else json.dumps(text or body, ensure_ascii=False, indent=2)
    return clean({**found, "at": datetime.now(timezone.utc).isoformat(), "text": text})


def message(name: str, body: object, event: str = "") -> None:
    """An application announced something, in its own words."""
    with db.pool.connection() as conn:
        queues.post(conn, "message", {"name": name, "body": body, "event": event or str(uuid.uuid4())}, f"signal:{name}")


def alerts(signals: list[dict]) -> None:
    with db.pool.connection() as conn:
        for signal in signals:
            queues.post(conn, "signal", {"name": ALERT, "signal": signal}, f"signal:{ALERT}")


def finished(content: dict) -> None:
    """A tool announces its end: {id, status, result, error, url}. An agent Tisserin did not start gives its name: {agent, id, …}."""
    if not isinstance(content, dict):
        raise ValueError("a JSON object is expected")
    content = {**content, "id": str(content.get("id") or uuid.uuid4())}
    found = STEP.fullmatch(content["id"])
    with db.pool.connection() as conn:
        queues.post(conn, "finished", content, f"run:{found[1]}" if found else None)


def topic(name: str, partition: int, offset: int, body: object) -> None:
    """A message of a topic some workflows read. The place reached is saved with it: it is dealt with once."""
    with db.pool.connection() as conn:
        if conn.execute("UPDATE places SET next = %s WHERE topic = %s AND partition = %s AND next <= %s", (offset + 1, name, partition, offset)).rowcount:
            queues.post(conn, "topic", {"topic": name, "body": body}, f"topic:{name}:{partition}")


def start(conn, workflow_id: int, graph: dict, source: str, output: str, signal: dict | None, context: dict[str, str]) -> str:
    """Someone starts a workflow: the run is seen at once, and an engine makes it go."""
    run = conn.execute("INSERT INTO runs (workflow_id, source, output, graph, context) VALUES (%s, %s, %s, %s, %s) RETURNING id::text",
                       (workflow_id, source, output, queues.Jsonb(graph), queues.Jsonb(context))).fetchone()
    queues.post(conn, "run", {"id": run["id"], "text": signal and signal["text"]}, f"run:{run['id']}")
    return run["id"]
