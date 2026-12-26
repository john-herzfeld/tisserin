"""Groups of nodes used again. A workflow that links one holds its number in what is drawn, and its nodes in what runs: the engines know nothing of all this.
Saving a group puts it again in every workflow that links it; runs in progress end as they began."""
from psycopg.types.json import Jsonb

from . import shared, triggers
from .graph import Graph, activation_errors, assembled, group_error, lost, structure_errors
from .i18n import t


class Refused(ValueError):
    pass


def contents(conn) -> dict[str, Graph]:
    return {str(row["id"]): Graph.model_validate(row["graph"]) for row in conn.execute("SELECT id, graph FROM groups").fetchall()}


def put_together(conn, drawing: Graph) -> tuple[Graph, dict | None]:
    """What runs, and what is drawn when it is something else. ValueError when it cannot be."""
    shared.filled(conn, drawing)
    if any(n.type == "linked" for n in drawing.nodes):
        conn.execute(shared.LOCK)
    runs = assembled(drawing, contents(conn))
    if errors := structure_errors(runs):
        raise ValueError(errors[0])
    return runs, None if runs is drawing else drawing.stored()


def using(conn, group_id: int, lock: str = "") -> list[dict]:
    return conn.execute(f"SELECT id, name, enabled, drawing FROM workflows WHERE deleted_at IS NULL AND drawing->'nodes' @> %s ORDER BY lower(name), id {lock}",
                        (Jsonb([{"type": "linked", "value": str(group_id)}]),)).fetchall()


def everything(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM groups ORDER BY lower(name), id").fetchall()
    return [{**row, "workflows": [w["name"] for w in using(conn, row["id"])]} for row in rows]


def checked(conn, content: Graph) -> None:
    shared.filled(conn, content)
    if error := group_error(content):
        raise Refused(error)


def create(conn, name: str, content: Graph, layout: dict) -> int:
    checked(conn, content)
    return conn.execute("INSERT INTO groups (name, graph, layout) VALUES (%s, %s, %s) RETURNING id", (name, Jsonb(content.stored()), Jsonb(layout))).fetchone()["id"]


def save(conn, group_id: int, name: str, content: Graph, layout: dict) -> None:
    """In every workflow too. Refused when one that is on could no longer run; one that is off loses the cables that led to a socket removed."""
    conn.execute(shared.LOCK)
    checked(conn, content)
    every = {**contents(conn), str(group_id): content}
    for row in using(conn, group_id, "FOR UPDATE"):
        drawing = Graph.model_validate(row["drawing"])
        gone = [e for n in drawing.nodes if n.type == "linked" and n.value == str(group_id) for e in lost(drawing, n.id, content)]
        if gone and row["enabled"]:
            raise Refused(t("{name} uses a socket you removed.", name=row["name"]))
        drawing.edges = [e for e in drawing.edges if e not in gone]
        runs = assembled(drawing, every)
        known = {(k["node_id"], k["value"]) for k in conn.execute("SELECT node_id, value FROM triggers WHERE workflow_id = %s", (row["id"],)).fetchall()}
        if errors := structure_errors(runs) or row["enabled"] and [e["text"] for e in activation_errors(runs, known)]:
            raise Refused(f"{row['name']}: {errors[0]}")
        conn.execute("UPDATE workflows SET graph = %s, drawing = %s, version = version + %s, updated_at = now() WHERE id = %s",
                     (Jsonb(runs.stored()), Jsonb(drawing.stored()), int(bool(gone)), row["id"]))
        triggers.sync(conn, row["id"], runs, row["enabled"])
    conn.execute("UPDATE groups SET name = %s, graph = %s, layout = %s, version = version + 1 WHERE id = %s", (name, Jsonb(content.stored()), Jsonb(layout), group_id))


def remove(conn, group_id: int) -> None:
    conn.execute(shared.LOCK)
    if used := using(conn, group_id):
        raise Refused(t("Used by {names}.", names=", ".join(w["name"] for w in used)))
    conn.execute("DELETE FROM groups WHERE id = %s", (group_id,))
