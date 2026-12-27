"""Workflows called by others: one that has an "in" is started by a "call" node, which waits for its end and gives what reached its "out" nodes.
Each call is a run of its own. runs.caller, "<run>:<step>", says who waits for it."""
from psycopg.types.json import Jsonb

from . import config, failures, queues, shared
from .graph import CALL_OUT, FAILED, SET, Edge, Graph, Node, assembled, structure_errors
from .groups import contents
from .i18n import t


class Refused(ValueError):
    pass


def is_called(graph: Graph) -> bool:
    return any(n.type == "in" for n in graph.nodes)


def sockets(graph: Graph, layout: dict | None = None) -> dict:
    """What a "call" of this workflow shows, from top to bottom. start: the entrance that starts it; inputs: those that only bring data."""
    height = lambda n: (layout or {}).get(n.id, {}).get("y", 0)  # noqa: E731
    entry, named = graph.entry(), lambda kind: [{"id": n.id, "name": n.value} for n in sorted(graph.nodes, key=height) if n.type == kind]
    return {"start": next((n["name"] for n in named("in") if n["id"] == entry), ""), "inputs": [n for n in named("in") if n["id"] != entry], "outputs": named("out")}


def callers(conn, workflow_id: int, lock: str = "") -> list[dict]:
    return conn.execute(f"SELECT id, name, enabled, graph, drawing FROM workflows WHERE deleted_at IS NULL AND id <> %s AND graph->'nodes' @> %s ORDER BY lower(name), id {lock}",
                        (workflow_id, Jsonb([{"type": "call", "value": str(workflow_id)}]))).fetchall()


def everything(conn) -> list[dict]:
    """The workflows that can be called."""
    rows = conn.execute("""SELECT id, name, enabled, graph, layout FROM workflows WHERE deleted_at IS NULL AND graph->'nodes' @> '[{"type": "in"}]' ORDER BY lower(name), id""").fetchall()
    return [{"id": r["id"], "name": r["name"], "ready": r["enabled"], "workflows": [w["name"] for w in callers(conn, r["id"])],
             "nodes": [{"type": n["type"], "value": n.get("value", "")[:200]} for n in r["graph"]["nodes"] if n["type"] not in ("in", "out")],
             **sockets(Graph.model_validate(r["graph"]), r["layout"])} for r in rows]


def lost(graph: Graph, called: str, content: Graph) -> list[Edge]:
    """The cables of the calls of a workflow whose socket does not exist, or no longer."""
    found, calls = sockets(content), {n.id for n in graph.nodes if n.type == "call" and n.value == called}
    inputs, outputs = {"", *(SET + n["id"] for n in found["inputs"])}, {FAILED, *(CALL_OUT + n["id"] for n in found["outputs"])}
    return [e for e in graph.edges if e.target in calls and e.input not in inputs or e.source in calls and e.output not in outputs]


def check(conn, workflow_id: int | None, graph: Graph) -> None:
    """Refused even for a draft. ValueError when a cable leads nowhere, or when a workflow would call itself."""
    wanted = {n.value for n in graph.nodes if n.type == "call"}
    if not wanted and not is_called(graph):
        return
    conn.execute(shared.LOCK)
    known = {str(r["id"]): Graph.model_validate(r["graph"]) for r in conn.execute(
        """SELECT id, graph FROM workflows WHERE deleted_at IS NULL AND (graph->'nodes' @> '[{"type": "in"}]' OR graph->'nodes' @> '[{"type": "call"}]')""").fetchall()}
    if any(called in known and called != str(workflow_id) and lost(graph, called, known[called]) for called in wanted):
        raise ValueError(t("A cable leads to a missing node."))
    seen, todo = set(), list(wanted)
    while todo:
        if (current := todo.pop()) == str(workflow_id):
            raise ValueError(t("A workflow cannot call itself, even through another."))
        if current in known and current not in seen:
            seen.add(current)
            todo += [n.value for n in known[current].nodes if n.type == "call"]


def errors(conn, graph: Graph) -> list[dict]:
    """The calls that cannot work yet, as activation_errors() says it."""
    found = []
    for node in graph.nodes:
        if node.type == "call" and not node.off:
            row = conn.execute("""SELECT name, enabled FROM workflows WHERE id::text = %s AND deleted_at IS NULL AND graph->'nodes' @> '[{"type": "in"}]'""", (node.value,)).fetchone()
            if not row:
                found.append({"node": node.id, "text": t("This workflow can no longer be called.")})
            elif not row["enabled"]:
                found.append({"node": node.id, "text": t("{name} is not complete yet.", name=row["name"])})
    return found


def follow(conn, workflow_id: int, graph: Graph, complete: bool) -> None:
    """A called workflow is about to be saved. Refused when a workflow that is on could no longer call it; one that is off loses the cables of the sockets removed."""
    conn.execute(shared.LOCK)
    for row in callers(conn, workflow_id, "FOR UPDATE"):
        gone = lost(Graph.model_validate(row["graph"]), str(workflow_id), graph)
        if row["enabled"] and gone:
            raise Refused(t("{name} uses a socket you removed.", name=row["name"]))
        if row["enabled"] and not complete:
            raise Refused(t("Used by {names}.", names=row["name"]))
        if not gone:
            continue
        drawing = Graph.model_validate(row["drawing"] or row["graph"])
        for edge in lost(drawing, str(workflow_id), graph):
            drawing.edges.remove(edge)
        runs = assembled(drawing, contents(conn))
        if problems := structure_errors(runs):
            raise Refused(f"{row['name']}: {problems[0]}")
        conn.execute("UPDATE workflows SET graph = %s, drawing = %s, version = version + 1, updated_at = now() WHERE id = %s",
                     (Jsonb(runs.stored()), row["drawing"] and Jsonb(drawing.stored()), row["id"]))


# --- while it runs --------------------------------------------------------------------

def last(conn, caller: str) -> dict | None:
    """The run a step waits for."""
    return conn.execute("""SELECT r.id::text, r.status, r.graph, r.workflow_id, w.name FROM runs r JOIN workflows w ON w.id = r.workflow_id
                           WHERE r.caller = %s ORDER BY r.created_at DESC LIMIT 1""", (caller,)).fetchone()


def order(conn, run_id: str, key: str, node: Node, text: str, brought: dict[str, str]) -> None:
    """Asks for a run of the workflow; or, when the one it had failed, for it to go on from there."""
    before = last(conn, f"{run_id}:{key}")
    again = failures.to_retry(conn, before["id"]) if before and before["status"] == "failed" else []
    for failed in again:
        failures.ask_again(conn, before["id"], failed)
    if not again:
        queues.post(conn, "call", {"run": run_id, "key": key, "workflow": node.value, "text": text, "brought": brought}, f"run:{run_id}")


def returned(conn, run_id: str) -> None:
    """A run ended, whatever its status: the step that waits for it, if there is one, will be told."""
    found = conn.execute("SELECT caller FROM runs WHERE id = %s AND caller IS NOT NULL", (run_id,)).fetchone()
    if found:
        queues.post(conn, "returned", {"id": run_id, "caller": found["caller"]}, f"run:{found['caller'].partition(':')[0]}")


def results(conn, run: dict) -> list[tuple[str, str]]:
    """What reached each "out", in order: [(output of the call, data)]."""
    outs = [n["id"] for n in run["graph"]["nodes"] if n["type"] == "out" and not n.get("off")]
    return [(CALL_OUT + s["node_id"], s["output"]) for s in conn.execute(
        "SELECT node_id, output FROM steps WHERE run_id = %s AND status = 'done' AND node_id = ANY(%s) ORDER BY finished_at, created_at, key", (run["id"], outs)).fetchall()]


def address(workflow_id: int) -> str:
    return f"{config.PUBLIC_URL}/?open={workflow_id}"
