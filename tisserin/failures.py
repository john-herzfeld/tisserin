"""What a workflow that fails says, and one that works again. Only the change counts: the tenth failure in a row says nothing more."""
from datetime import datetime

from . import config
from .graph import ANY, FAILED, RECOVERED, Node
from .i18n import said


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
    return node.get("type", "").capitalize()


def message(conn, run_id: str, output: str) -> dict | None:
    """What the next node gets, and the {{names}}. None when the run is gone."""
    run = conn.execute("""SELECT r.workflow_id, r.graph, r.finished_at, w.name FROM runs r JOIN workflows w ON w.id = r.workflow_id
                          WHERE r.id = %s""", (run_id,)).fetchone()
    if not run:
        return None
    failed = conn.execute("SELECT node_id, error FROM steps WHERE run_id = %s AND status = 'failed' ORDER BY finished_at LIMIT 1", (run_id,)).fetchone() if output == FAILED else None
    node = next((n for n in run["graph"]["nodes"] if failed and n["id"] == failed["node_id"]), None)
    step, at = step_name(node) if node else "", (run["finished_at"] or datetime.now(config.ZONE)).astimezone(config.ZONE)
    error = (failed["error"] if failed else "").removeprefix(f"{node.get('value', '')}: " if node else "")
    url, when = f"{config.PUBLIC_URL}/?open={run['workflow_id']}", {"date": f"{at:%d/%m}", "time": f"{at:%H:%M}"}
    if output == RECOVERED:
        lines = [said("{workflow} works again", workflow=run["name"]), said("Since {date} at {time}.", **when)]
    elif step:
        lines = [said("{workflow} failed", workflow=run["name"]), said("On {date} at {time}, step “{step}”: {error}", step=step, error=error[:2000], **when)]
    else:
        lines = [said("{workflow} failed", workflow=run["name"]), said("On {date} at {time}.", **when)]
    return {"text": "\n".join([*lines, said("Open the workflow: {url}", url=url)]), "workflow": run["name"], "step": step, "error": error, "url": url}


def sample(conn, node: Node, output: str) -> dict | None:
    """To run by hand: the last failure of what it watches."""
    found = conn.execute("""SELECT r.id::text FROM runs r JOIN workflows w ON w.id = r.workflow_id AND w.deleted_at IS NULL
                            WHERE r.status = 'failed' AND (%s = %s OR w.id::text = %s) ORDER BY r.created_at DESC LIMIT 1""", (node.value, ANY, node.value)).fetchone()
    return found and message(conn, found["id"], output)
