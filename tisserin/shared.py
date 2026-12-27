"""The schemas and the prompts several workflows share. A node that uses one names it, and holds a copy: the engines know nothing of all this.
Saving a shared one writes that copy again everywhere, and for a schema the keys that Key Value nodes read in the answers."""
import json

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .graph import ACTIONABLE, INSIDE, Graph, Node, value_error
from . import config, db
from .i18n import t

KINDS = ("schema", "prompt")  # a type of node, its setting that holds the name of the shared one, and with an "s" the table of these
LOCK = "SELECT pg_advisory_xact_lock(7475)"  # a workflow is not linked to what is being saved
SAME = ("if", "preview", "strip", "replace", "foreach", "collect")  # what they give has the keys of what they get


class Unknown(LookupError):
    pass


class Renamed(BaseModel):
    path: list[str] = Field(min_length=1, max_length=50)  # as it was; the items of a list count for nothing
    name: str = Field(min_length=1, max_length=200)


class Shared(BaseModel):
    content: str = Field(max_length=100_000)
    version: int = 0  # 0: a new one
    renamed: list[Renamed] = Field([], max_length=500)  # the keys of a schema


def error(kind: str, content: str) -> str | None:
    return value_error(Node(id=kind, type=kind, value=content))


def properties(schema: object) -> dict:
    while isinstance(schema, dict) and isinstance(schema.get("items"), dict):
        schema = schema["items"]
    found = schema.get("properties") if isinstance(schema, dict) else None
    return found if isinstance(found, dict) else {}


def holds(schema: object, path: tuple[str, ...]) -> bool:
    for name in path:
        if name not in (inside := properties(schema)):
            return False
        schema = inside[name]
    return True


def under(schema: object, path: tuple[str, ...]) -> object:
    for name in path:
        schema = properties(schema).get(name)
    return schema


def readers(graph: Graph, start: str, schema: object) -> dict[str, tuple[tuple[str, ...], list[str]]]:
    """The Key Values that read the answers to a schema: {node: (where the data it gets is in the schema, its key in parts)}."""
    nodes, found = {n.id: n for n in graph.nodes}, {}
    todo: list[tuple[str, tuple[str, ...] | None]] = [(start, None)]  # None: before the agent, where the schema is asked for
    seen = set()
    while todo:
        current, place = todo.pop()
        if (current, place) in seen:
            continue
        seen.add((current, place))
        for edge in graph.edges:
            if edge.source != current or place is not None and edge.input:
                continue
            node = nodes[edge.target]
            if place is None:
                if node.type in ACTIONABLE and not node.off:
                    passes = node.type == "action" and node.value in config.ACTIONS and config.ACTIONS[node.value].passes
                    todo.append((node.id, None if passes else ()))
                elif node.type in ("union", *SAME) or node.off:
                    todo.append((node.id, None))
            elif node.off or node.type in SAME or node.type == "action" and node.value in config.ACTIONS and config.ACTIONS[node.value].passes:
                todo.append((node.id, place))
            elif node.type == "keyvalue" and (key := node.params.get("key", "").strip()) and not any(e.target == node.id and e.input == "key" for e in graph.edges):
                parts = [key] if key in properties(under(schema, place)) else key.split(".")
                found[node.id] = place, parts
                todo.append((node.id, (*place, *(p for p in parts if not p.isdigit())) if node.value == "get" else place))
    return found


def applied(graph: Graph, kind: str, name: str, before: str, new: Shared) -> dict:
    """Puts a new version in a workflow. What changed: {nodes, renamed, broken}."""
    if kind == "prompt":
        for node in (found := [n for n in graph.nodes if n.type == kind and n.params.get(kind) == name]):
            node.value = new.content
        return {"nodes": {n.id: {"value": n.value} for n in found}, "renamed": [], "broken": []}
    old = json.loads(before)
    names = {tuple(r.path): r.name for r in new.renamed}
    schema, changed, renamed, broken = json.loads(new.content), {}, [], []
    read: dict[str, tuple[tuple[str, ...], list[str]]] = {}
    for node in graph.nodes:
        if node.type == kind and node.params.get(kind) == name:
            read |= readers(graph, node.id, old)
            node.value = new.content
            changed[node.id] = {"value": node.value}
    for node_id, (place, parts) in read.items():
        path, was, now = place, list(place), []
        now_at = [names.get(place[:i + 1], part) for i, part in enumerate(place)]
        for part in parts:
            if part.isdigit() and part not in properties(under(old, path)):
                now.append(part)
                continue
            path = (*path, part)
            was.append(part)
            now.append(names.get(path, part))
            now_at.append(now[-1])
        node = graph.node(node_id)
        if now != parts:
            node.params = {**node.params, "key": ".".join(now)}
            changed[node_id] = {"params": node.params}
            renamed.append(".".join(now))
        if holds(old, tuple(was)) and not holds(schema, tuple(now_at)):
            broken.append(".".join(now))
    return {"nodes": changed, "renamed": renamed, "broken": broken}


def using(conn, kind: str, name: str, lock: str = "") -> list[dict]:
    return conn.execute(f"SELECT id, name, version, graph, drawing FROM workflows WHERE deleted_at IS NULL AND graph->'nodes' @> %s ORDER BY lower(name), id {lock}",
                        (Jsonb([{"type": kind, "params": {kind: name}}]),)).fetchall()


def groups_using(conn, kind: str, name: str) -> list[dict]:
    return conn.execute("SELECT id, name, graph FROM groups WHERE graph->'nodes' @> %s ORDER BY lower(name), id", (Jsonb([{"type": kind, "params": {kind: name}}]),)).fetchall()


def redraw(graph: dict | None, changes: dict[str, dict]) -> dict | None:
    return graph and {**graph, "nodes": [{**n, **changes.get(n["id"], {})} for n in graph["nodes"]]}


def everything(conn, kind: str) -> list[dict]:
    rows = conn.execute(f"SELECT name, content, version FROM {kind}s ORDER BY lower(name), name").fetchall()
    return [{**row, "workflows": [w["name"] for w in (*using(conn, kind, row["name"]), *groups_using(conn, kind, row["name"]))]} for row in rows]


def change(conn, kind: str, name: str, new: Shared, keep: bool, author: str = "") -> list[dict]:
    """What a new version does to each workflow that uses it; keep: does it. Unknown when there is no such version."""
    if keep:
        conn.execute(LOCK)
    old = conn.execute(f"SELECT content, version FROM {kind}s WHERE name = %s", (name,)).fetchone()
    if (old["version"] if old else 0) != new.version:
        raise Unknown(name)
    found, held = [], {}  # held: {number of a group: {its node: what changes}}, seen from the workflows that link it
    for group in groups_using(conn, kind, name) if old else []:
        held[str(group["id"])] = applied(Graph.model_validate(group["graph"]), kind, name, old["content"], new)["nodes"]
    for row in using(conn, kind, name, "FOR UPDATE" if keep else "") if old else []:
        graph = Graph.model_validate(row["graph"])
        effect = applied(graph, kind, name, old["content"], new)
        # Only a renamed key makes the copies open elsewhere out of date: the schema itself is put again at every save.
        version = row["version"] + bool(effect["renamed"])
        if keep:
            linked = {n["id"]: n["value"] for n in (row["drawing"] or {"nodes": []})["nodes"] if n["type"] == "linked"}
            for node_id, change in effect["nodes"].items():
                link, _, node = node_id.partition(INSIDE)
                if link in linked and node:
                    held.setdefault(linked[link], {})[node] = change
            drawing = redraw(row["drawing"], effect["nodes"])
            conn.execute("UPDATE workflows SET graph = %s, drawing = %s, version = %s, updated_at = now() WHERE id = %s", (Jsonb(graph.stored()), drawing and Jsonb(drawing), version, row["id"]))
        found.append({"id": row["id"], "name": row["name"], "version": version, **effect})
    if keep:
        for group_id, changes in held.items():
            before = conn.execute("SELECT graph FROM groups WHERE id = %s", (group_id,)).fetchone()["graph"]
            conn.execute("UPDATE groups SET graph = %s, version = version + %s WHERE id = %s", (Jsonb(redraw(before, changes)), int(any("params" in c for c in changes.values())), group_id))
        conn.execute(f"""INSERT INTO {kind}s (name, content) VALUES (%s, %s)
                         ON CONFLICT (name) DO UPDATE SET content = EXCLUDED.content, version = {kind}s.version + 1""", (name, new.content))
        conn.execute("INSERT INTO changes (kind, name, content, author) VALUES (%s, %s, %s, %s)", (kind, name, new.content, author))
    return found


def remove(conn, kind: str, name: str, author: str = "") -> None:
    """ValueError when a workflow uses it."""
    conn.execute(LOCK)
    if used := [*using(conn, kind, name), *groups_using(conn, kind, name)]:
        raise ValueError(t("Used by {names}.", names=", ".join(w["name"] for w in used)))
    if conn.execute(f"DELETE FROM {kind}s WHERE name = %s", (name,)).rowcount:
        conn.execute("INSERT INTO changes (kind, name, author) VALUES (%s, %s, %s)", (kind, name, author))


def filled(conn, graph: Graph) -> None:
    """A node that names something shared gets it as it is now. One that names none known, from elsewhere, keeps what it holds."""
    nodes = [n for n in graph.nodes if n.type in KINDS and n.type in n.params]
    if not nodes:
        return
    conn.execute(LOCK)
    known = {(kind, s["name"]): s["content"] for kind in KINDS for s in conn.execute(f"SELECT name, content FROM {kind}s").fetchall()}
    for node in nodes:
        if (named := (node.type, node.params[node.type])) in known:
            node.value = known[named]
        else:
            node.params = {}
