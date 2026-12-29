"""tisserin web                                 the editor, the API, and what arrives from outside
tisserin engine                              makes the workflows go
tisserin worker                              does what they ask: agents, actions, readings
                                             the three are needed; start as many of each as you like
tisserin health                              is the engine or the worker of this machine alive?
tisserin password                            chooses a new password, for who can no longer sign in
tisserin workflows                           the workflows, what starts them and when
tisserin schedule WORKFLOW --cron "…"        changes the cron of a workflow (its name or number)
"""
import argparse
import getpass
import json
import os
import sys
from datetime import timedelta

# An agent may set its own rhythm: neither in a loop, nor almost never.
SHORTEST, LONGEST = timedelta(hours=20), timedelta(days=32)


def serve(role: str) -> None:
    if role != "web":
        return work(role)
    import uvicorn
    uvicorn.run("tisserin.app:app", host=os.environ.get("TISSERIN_HOST") or "127.0.0.1", port=int(os.environ.get("TISSERIN_PORT") or 7474),
                access_log=False)  # an address may hold a token


def work(role: str) -> None:
    import logging
    import signal
    import threading

    from . import db, settings
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per address, with its parameters: they may be secret
    db.pool.open(wait=True)
    db.migrate()
    settings.current.begin()
    follower = settings.Follower()
    follower.start()
    if role == "engine":
        from . import engine
        engine.upgrade()
        service = engine.Engine()
    else:
        from .worker import Worker
        service = Worker()
    ended = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: ended.set())
    service.start()
    ended.wait()
    service.stop()
    follower.stop()
    os._exit(0)  # without waiting for an address that has not answered


def health() -> None:
    import socket

    from . import db, queues
    if not db.query(f"SELECT 1 FROM processes WHERE host = %s AND beat_at > now() - interval '{queues.ALIVE}'", socket.gethostname()):
        raise SystemExit("no sign of life")


def password() -> str:
    from . import access, settings
    if not settings.CIPHER:
        raise SystemExit("Set TISSERIN_KEY first: the password is kept encrypted.")
    if sys.stdin.isatty():
        chosen = getpass.getpass("New password: ")
        if getpass.getpass("Again: ") != chosen:
            raise SystemExit("They are different.")
    else:
        chosen = sys.stdin.readline().rstrip("\r\n")
    try:
        access.choose(chosen, "")
    except settings.Refused as error:
        raise SystemExit(str(error))
    return "Saved. Those who had signed in with the old one have to sign in again."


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
    commands = parser.add_subparsers(dest="command", required=True)
    for role in ("web", "engine", "worker", "health"):
        commands.add_parser(role)
    commands.add_parser("password")
    commands.add_parser("workflows")
    setter = commands.add_parser("schedule")
    setter.add_argument("workflow")
    setter.add_argument("--cron", required=True)
    args = parser.parse_args(arguments)
    if args.command in ("web", "engine", "worker"):
        return serve(args.command)
    from . import db
    if opened := db.pool.closed:
        db.pool.open()
    try:
        if args.command == "health":
            return health()
        from . import settings
        settings.current.follow()
        if args.command == "password":
            return print(password())
        print(json.dumps(workflows(), ensure_ascii=False, indent=1, default=str) if args.command == "workflows" else schedule(args.workflow, args.cron))
    finally:
        if opened:
            db.pool.close()


if __name__ == "__main__":
    main()
