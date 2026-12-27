"""What a workflow says when it ends, and how its run is done again. For a failure only the change counts: the tenth in a row says nothing more."""
import re
from datetime import datetime

from . import config, db, queues
from .graph import ANY, FAILED, READ, RECOVERED, SUCCEEDED, Node
from .i18n import said, t

UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def changed(conn, workflow_id: int, status: str) -> bool:
    """Keeps how it goes. True when it just failed, or works for the first time since."""
    failing = status == "failed"
    return bool(conn.execute("UPDATE workflows SET failing = %s WHERE id = %s AND enabled AND deleted_at IS NULL AND failing <> %s",
                             (failing, workflow_id, failing)).rowcount)


def step_name(node: dict) -> str:
    kind, value = node["type"], node.get("value", "")
    if kind in ("agent", "dbread", "dbwrite", "dbrows"):
        return config.title(value)
    if kind == "action":
        return value in config.ACTIONS and config.ACTIONS[value].title or config.title(value.rpartition(".")[2], value)
    return "HTTP" if kind == "http" else node.get("type", "").capitalize()


def called_name(conn, workflow_id: str) -> str:
    found = conn.execute("SELECT name FROM workflows WHERE id::text = %s", (workflow_id,)).fetchone()
    return found["name"] if found else ""


def by_a_call(conn, run_id: str) -> bool:
    """Did it fail only because a workflow it calls did? That one already said so."""
    found = conn.execute("""SELECT EXISTS (SELECT 1 FROM runs c WHERE c.caller = s.run_id || ':' || s.key AND c.status = 'failed') AS called
                            FROM steps s WHERE s.run_id = %s AND s.status = 'failed'""", (run_id,)).fetchall()
    return bool(found) and all(s["called"] for s in found)


def message(conn, run_id: str, output: str) -> dict | None:
    """What the next node gets, and the {{names}}. None when the run is gone."""
    run = conn.execute("""SELECT r.workflow_id, r.graph, r.status, r.finished_at, w.name FROM runs r JOIN workflows w ON w.id = r.workflow_id
                          WHERE r.id = %s""", (run_id,)).fetchone()
    if not run:
        return None
    is_failed = output == FAILED or output != RECOVERED and run["status"] == "failed"
    failed = conn.execute("SELECT node_id, error FROM steps WHERE run_id = %s AND status = 'failed' ORDER BY finished_at LIMIT 1", (run_id,)).fetchone() if is_failed else None
    node = next((n for n in run["graph"]["nodes"] if failed and n["id"] == failed["node_id"]), None)
    step, at = (called_name(conn, node["value"]) if node["type"] == "call" else step_name(node)) if node else "", (run["finished_at"] or datetime.now(config.ZONE)).astimezone(config.ZONE)
    error = (failed["error"] if failed else "").removeprefix(f"{node.get('value', '')}: " if node else "")
    url, when = f"{config.PUBLIC_URL}/?open={run['workflow_id']}", {"date": f"{at:%d/%m}", "time": f"{at:%H:%M}"}
    if output == RECOVERED:
        lines = [said("{workflow} works again", workflow=run["name"]), said("Since {date} at {time}.", **when)]
    elif not is_failed:
        lines = [last_result(conn, run_id) or said("{workflow} succeeded", workflow=run["name"])]
    elif step:
        lines = [said("{workflow} failed", workflow=run["name"]), said("On {date} at {time}, step “{step}”: {error}", step=step, error=error[:2000], **when)]
    else:
        lines = [said("{workflow} failed", workflow=run["name"]), said("On {date} at {time}.", **when)]
    if is_failed or output == RECOVERED:  # the result of a run goes on as it is
        lines.append(said("Open the workflow: {url}", url=url))
    return {"text": "\n".join(lines), "workflow": run["name"], "status": FAILED if is_failed else SUCCEEDED, "step": step, "error": error, "url": url, "run": run_id}


def last_result(conn, run_id: str) -> str:
    """What the last node of a run gave."""
    found = conn.execute("""SELECT output FROM steps WHERE run_id = %s AND status = 'done' AND output <> ''
                            ORDER BY finished_at DESC, created_at DESC LIMIT 1""", (run_id,)).fetchone()
    return found["output"] if found else ""


def to_retry(conn, run_id: str) -> list[str]:
    """The nodes of a run that failed and can be done again."""
    return [row["node_id"] for row in conn.execute(
        """SELECT DISTINCT s.node_id FROM runs r JOIN workflows w ON w.id = r.workflow_id AND w.deleted_at IS NULL
           JOIN steps s ON s.run_id = r.id AND s.status = 'failed'
           JOIN LATERAL jsonb_array_elements(r.graph->'nodes') n(node) ON n.node->>'id' = s.node_id AND n.node->>'type' = ANY(%s)
           WHERE r.id = %s AND r.status IN ('running', 'failed')""", (["agent", "action", "http", "dbwrite", "call", *READ], run_id)).fetchall()]


def ask_again(conn, run_id: str, node_id: str) -> None:
    queues.post(conn, "retry", {"id": run_id, "node": node_id}, f"run:{run_id}")


def retry(runs: str) -> None:
    """Asked by a workflow, for the run that started it, or those a "collect" kept. Once each: what is not repaired would go round and round."""
    asked = 0
    with db.pool.connection() as conn:
        for run_id in filter(UUID.fullmatch, runs.split("|")):
            nodes = to_retry(conn, run_id)
            if nodes and conn.execute("UPDATE runs SET retried = true WHERE id = %s AND NOT retried", (run_id,)).rowcount:
                for node_id in nodes:
                    ask_again(conn, run_id, node_id)
                asked += 1
    if not asked:
        raise ValueError(t("Nothing to retry: nothing failed, or it was already done once."))


def sample(conn, node: Node, output: str) -> dict | None:
    """To run by hand: the last run of what it watches that ended this way."""
    found = conn.execute("""SELECT r.id::text FROM runs r JOIN workflows w ON w.id = r.workflow_id AND w.deleted_at IS NULL
                            WHERE r.status = ANY(%s) AND (%s = %s OR w.id::text = %s) ORDER BY r.created_at DESC LIMIT 1""",
                         (["done"] if output == SUCCEEDED else ["failed"] if output in (FAILED, RECOVERED) else ["done", "failed"], node.value, ANY, node.value)).fetchone()
    return found and message(conn, found["id"], output)
