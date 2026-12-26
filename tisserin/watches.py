"""The tables whose new rows start a workflow. The engine asks for them, a worker looks, and the place reached is kept with the run it starts: a row starts one run.
What was there before the workflow was on starts nothing."""
import json
import logging

from . import config, queues
from .graph import Node

log = logging.getLogger("tisserin.watches")
PATIENCE = 3  # looks that fail in a row before the workflow says so


def follow(conn, workflow_id: int, nodes: list[Node]) -> None:
    """Aligned with the workflow. The place reached stays as long as the table is the same."""
    wanted = {n.id: (n.value, n.params["table"], n.params["column"]) for n in nodes}
    for row in conn.execute("SELECT * FROM watches WHERE workflow_id = %s", (workflow_id,)).fetchall():
        if wanted.get(row["node_id"]) != (row["base"], row["table"], row["column"]):
            conn.execute("DELETE FROM watches WHERE workflow_id = %s AND node_id = %s", (workflow_id, row["node_id"]))
    for node in nodes:
        conn.execute("""INSERT INTO watches (workflow_id, node_id, base, "table", "column", minutes) VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (workflow_id, node_id) DO UPDATE SET minutes = EXCLUDED.minutes""", (workflow_id, node.id, *wanted[node.id], node.minutes()))


def ask(conn) -> None:
    """Orders a look at each table when its time has come."""
    for row in conn.execute("""UPDATE watches SET asked_at = now() WHERE (workflow_id, node_id) IN (
                                   SELECT workflow_id, node_id FROM watches WHERE asked_at IS NULL OR asked_at < now() - make_interval(mins => minutes) FOR UPDATE SKIP LOCKED)
                               RETURNING *""").fetchall():
        base = config.DATABASES.get(row["base"])
        if base and row["place"] != base.place:  # another server: its rows have nothing to do with those
            row["position"] = None
            conn.execute("UPDATE watches SET place = %s, position = NULL WHERE workflow_id = %s AND node_id = %s", (base.place, row["workflow_id"], row["node_id"]))
        queues.order(conn, queues.Task(f"rows:{row['workflow_id']}:{row['node_id']}", "dbrows", row["base"], params={
            "table": row["table"], "column": row["column"], "position": json.dumps(row["position"])}), light=True)


def on_answer(conn, name: str, answer: queues.Answer) -> dict | None:
    """Keeps the place reached. The run to start, if any."""
    workflow_id, _, node_id = name.partition(":")
    row = conn.execute("""SELECT t.*, w.graph FROM watches t JOIN workflows w ON w.id = t.workflow_id
                          WHERE t.workflow_id = %s AND t.node_id = %s FOR UPDATE OF t""", (int(workflow_id), node_id)).fetchone()
    if not row:
        return None
    run = {"workflow_id": row["workflow_id"], "graph": row["graph"], "source": node_id}
    if answer.status != "done":
        log.warning("%s, %s cannot be read: %s", row["base"], row["table"], answer.error)
        conn.execute("UPDATE watches SET fails = fails + 1 WHERE workflow_id = %s AND node_id = %s", (row["workflow_id"], node_id))
        return {**run, "problem": answer.error} if row["fails"] + 1 == PATIENCE else None
    found = json.loads(answer.result)
    if (found["table"], found["column"], json.loads(found["position"])) != (row["table"], row["column"], row["position"]):
        return None  # asked before it changed
    conn.execute("UPDATE watches SET position = %s, fails = 0, asked_at = CASE WHEN %s THEN NULL ELSE asked_at END WHERE workflow_id = %s AND node_id = %s",
                 (queues.Jsonb(found["to"]), found["more"], row["workflow_id"], node_id))
    return {**run, "output": found["rows"]} if found["rows"] else None
