"""tisserin                                     the editor and the engine
tisserin workflows                           the workflows, what starts them and when
tisserin schedule WORKFLOW --cron "…"        changes the cron of a workflow (its name or number)
"""
import argparse
import json
import os
from datetime import timedelta

# An agent may set its own rhythm: neither in a loop, nor almost never.
SHORTEST, LONGEST = timedelta(hours=20), timedelta(days=32)


def serve() -> None:
    import uvicorn
    uvicorn.run("tisserin.app:app", host=os.environ.get("TISSERIN_HOST") or "127.0.0.1", port=int(os.environ.get("TISSERIN_PORT") or 7474),
                access_log=False)  # an address may hold a token


def workflows() -> list[dict]:
    from . import db
    after = {r["workflow_id"]: r["next_at"] for r in db.query("SELECT workflow_id, min(next_at) next_at FROM triggers GROUP BY 1")}

    def values(row: dict, *types: str) -> list[str]:
        return [n.get("value", "") for n in row["graph"]["nodes"] if n["type"] in types]
    return [{"id": r["id"], "name": r["name"], "enabled": r["enabled"], "next_at": after.get(r["id"]), "crons": values(r, "cron"),
             "signals": values(r, "signal", "alert", "kafka"), "agents": values(r, "agent")}
            for r in db.query("SELECT * FROM workflows WHERE deleted_at IS NULL ORDER BY id")]


def schedule(which: str, cron: str) -> str:
    from fastapi import HTTPException

    from . import app, config, db
    from .graph import Graph, next_time
    found = db.query("SELECT * FROM workflows WHERE deleted_at IS NULL AND (name = %s OR id::text = %s)", which, which)
    if len(found) != 1:
        raise SystemExit(f"{len(found)} workflows named “{which}”: see tisserin workflows")
    [workflow] = found
    graph = Graph.model_validate(workflow["graph"])
    crons = [n for n in graph.nodes if n.type == "cron"]
    if len(crons) != 1:
        raise SystemExit("This workflow does not have exactly one cron: change it in the editor.")
    try:
        times = [next_time("cron", cron)]
        for _ in range(12):
            times.append(next_time("cron", cron, times[-1]))
    except ValueError as error:
        raise SystemExit(f"Invalid cron: {error}")
    gaps = [b - a for a, b in zip(times, times[1:])]
    if min(gaps) < SHORTEST or max(gaps) > LONGEST:
        raise SystemExit("Refused: from once a day to once a month.")
    before, crons[0].value = crons[0].value, cron
    try:
        app.save_workflow(workflow["id"], app.Workflow(name=workflow["name"], version=workflow["version"], enabled=workflow["enabled"], graph=graph))
    except HTTPException as error:
        raise SystemExit(json.dumps(error.detail, ensure_ascii=False))
    return f"{before} -> {cron}. Next: {', '.join(f'{at.astimezone(config.ZONE):%Y-%m-%d %H:%M}' for at in times[:3])} ({config.ZONE.key})." + (
        "" if workflow["enabled"] else " This workflow is off.")


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tisserin", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("workflows")
    setter = commands.add_parser("schedule")
    setter.add_argument("workflow")
    setter.add_argument("--cron", required=True)
    args = parser.parse_args(arguments)
    if not args.command:
        return serve()
    from . import db
    if opened := db.pool.closed:
        db.pool.open()
    try:
        print(json.dumps(workflows(), ensure_ascii=False, indent=1, default=str) if args.command == "workflows" else schedule(args.workflow, args.cron))
    finally:
        if opened:
            db.pool.close()


if __name__ == "__main__":
    main()
