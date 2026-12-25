"""Runs the workflows: times, going from node to node, sending work to the tools."""
import json
import logging
import re
import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from functools import cache
from itertools import chain

from psycopg.types.json import Jsonb

from . import calendars, config, db, kafka, tools
from .graph import FIRING, ITEMS, MAX_HELD, NOW, ON_TRIGGER, READ, RESOLVED, SET, TEXT, TIMES, Edge, Graph, Node, as_value, calculate, fill, items, key_value, meets, merge, next_time, pick, rework, timestamp, together, variables
from .i18n import said, t
from .monitoring import ALERT, ERRORS
from .tools import Answer, Job
from .web import MAX_BYTES

log = logging.getLogger("tisserin.engine")
STEP = re.compile(r"([0-9a-f-]{36}):([A-Za-z0-9-]{1,40}(?:~\d+)?)")
# A tool that never answers: the run does not stay open forever.
REMOTE_TIMEOUT = "24 hours"
KEEP_SIGNALS = "30 days"
SHOWN = 20  # the runs the editor shows for a workflow
READER = config.Target("read")
# A tool that is restarting: it is asked again, for a while.
RETRY_EVERY, RETRY_FOR = "10 seconds", "10 minutes"


def upgrade() -> None:
    """Workflows saved with nodes that changed since are saved again."""
    with db.pool.connection() as conn:
        for row in conn.execute("""SELECT id, graph FROM workflows WHERE graph->'nodes' @> '[{"type": "filter"}]' OR graph->'nodes' @> '[{"type": "group"}]' FOR UPDATE""").fetchall():
            conn.execute("UPDATE workflows SET graph = %s WHERE id = %s", (Jsonb(Graph.model_validate(row["graph"]).stored()), row["id"]))


def sync_triggers(conn, workflow_id: int, graph: Graph, enabled: bool) -> None:
    """Aligns the triggers with the graph. An unchanged start keeps its next time (or stays past)."""
    before = {(r["node_id"], r["type"], r["value"]): r["next_at"] for r in conn.execute(
        "DELETE FROM triggers WHERE workflow_id = %s RETURNING *", (workflow_id,))}
    for node, output in graph.sources() if enabled else []:
        if node.type == "collect" or node.off:
            continue  # started by what reaches it, or not at all
        kind, value = node.type, output or node.value
        at, now = before.get((node.id, kind, value)), datetime.now(timezone.utc)
        if kind == "event" and (at is None or at > now):  # the same output may now wait for another event
            at = calendars.next_at(conn, node, output, now)
        elif kind in TIMES and (node.id, kind, value) not in before:
            at = next_time(kind, value)
        conn.execute("INSERT INTO triggers (workflow_id, node_id, type, value, next_at) VALUES (%s, %s, %s, %s, %s)",
                     (workflow_id, node.id, kind, value, at))
    holding = [n for n in graph.nodes if n.type == "collect" and n.value != ITEMS] if enabled else []
    conn.execute("DELETE FROM held WHERE workflow_id = %s AND node_id <> ALL(%s)", (workflow_id, [n.id for n in holding]))
    for node in holding:
        if node.value != ON_TRIGGER and not node.off:  # it waited for a trigger before
            conn.execute("""UPDATE held SET due_at = now() + make_interval(mins => %s)
                            WHERE workflow_id = %s AND node_id = %s AND due_at = 'infinity'""", (node.minutes(), workflow_id, node.id))


def start_run(conn, workflow_id: int, graph: dict, source: str, *, signal: str = "", output: str | None = None,
              context: dict[str, str] | None = None, event: str | None = None, url: str = "", ancestors: list[int] = ()) -> str | None:
    """The run created; None when it exists already, or when an "if" stops it at once: it would have nothing to show.
    output: the data of the start, when it is known (signal received, answer of an agent); context: what the {{names}} are worth."""
    run = conn.execute(
        """INSERT INTO runs (workflow_id, source, output, graph, context, ancestors, event) VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT DO NOTHING RETURNING id::text, workflow_id, source, output, context, ancestors""",
        (workflow_id, source, signal, Jsonb(graph), Jsonb(context or {}), list(ancestors), event)).fetchone()
    if not run:
        return None
    parsed = Graph.model_validate(graph)
    if parsed.node(source).type in TIMES:
        output = timestamp()
    progress = Progress(conn, run, parsed)
    if output is None:
        progress.activate(parsed.node(source))
    else:
        progress.add(parsed.node(source), "", "done", output=output, url=url)
    progress.advance()
    if all(s["status"] == "skipped" for s in progress.steps.values() if s["node_id"] != source) and len(progress.steps) > 1:
        conn.execute("DELETE FROM runs WHERE id = %s", (run["id"],))
        return None
    return run["id"]


class Later(Exception):
    """Something still has to arrive."""


class Progress:
    """A run, whose row is locked or has just been created."""

    def __init__(self, conn, run: dict, graph: Graph) -> None:
        self.conn, self.run, self.graph = conn, run, graph
        self.node = {n.id: n for n in graph.nodes}.__getitem__
        self.reach, self.leaving = cache(graph.reachable), cache(graph.leaving)  # the graph of a run does not change
        self.steps: dict[str, dict] = {}
        self.of: dict[str, list[dict]] = {}  # the steps of each node
        self.after: dict[str, set[tuple[str, bool]]] = {}  # what each step started: a node, and whether by its input "now"
        self.arrived: deque[dict] = deque()  # done, and their cables are still to follow
        self.waiting: dict[str, dict] = {}  # for their cables, without the unions
        self.unions: dict[str, dict] = {}
        self.sent: dict[str, dict] = {}  # queued or sent: an answer will come
        self.trails: dict[str, tuple[str, ...]] = {}
        self.at: dict[tuple[str, ...], list[dict]] = {}  # the steps of an item, by trail
        self.under: dict[tuple[str, ...], list[dict]] = {}  # the same, with those of the items inside it
        self.path = self.reach(run["source"], run["output"])
        found = conn.execute(
            """SELECT key, node_id, parent, status, input, output, branch FROM steps WHERE run_id = %s
               ORDER BY finished_at NULLS LAST, created_at, key""", (run["id"],)).fetchall()
        self.steps = {s["key"]: s for s in found}
        for step in found:
            self.keep(step)

    def keep(self, step: dict) -> None:
        self.steps[step["key"]] = step
        self.of.setdefault(step["node_id"], []).append(step)
        self.after.setdefault(step["parent"], set()).add((step["node_id"], step["branch"] == NOW))
        trail, step["place"] = self.trail(step), len(self.under.get((), ()))
        self.at.setdefault(trail, []).append(step)
        for depth in range(len(trail) + 1):
            self.under.setdefault(trail[:depth], []).append(step)
        self.sort(step)

    def sort(self, step: dict) -> None:
        """By what is left to do with it."""
        key, status = step["key"], step["status"]
        self.waiting.pop(key, None), self.unions.pop(key, None)
        if status == "done":
            self.arrived.append(step)
        elif status == "waiting":
            (self.unions if self.node(step["node_id"]).type == "union" else self.waiting)[key] = step
        elif status in ("queued", "sent"):
            self.sent[key] = step

    def add(self, node: Node, parent: str, status: str, *, input: str = "", output: str = "", error: str = "",
            url: str = "", branch: str = "") -> None:
        times = len(self.of.get(node.id, ()))
        key = f"{node.id}~{times + 1}" if times else node.id
        self.conn.execute(
            """INSERT INTO steps (run_id, key, node_id, parent, status, input, output, error, url, branch, created_at, finished_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp(), CASE WHEN %s IN ('done', 'failed', 'skipped') THEN clock_timestamp() END)""",
            (self.run["id"], key, node.id, parent, status, input, output, error, url, branch, status))
        self.keep({"key": key, "node_id": node.id, "parent": parent, "status": status, "input": input, "output": output, "branch": branch})

    def activate(self, node: Node, parent: str = "", data: str = "") -> None:
        """A cable starts this node, and brings its data."""
        if node.off:
            self.add(node, parent, "done", output=data, branch="true" if node.type == "if" else "")
        elif node.type in ("prompt", "json"):
            self.add(node, parent, "done", output=node.value)
        elif node.type == "preview":
            self.add(node, parent, "done", output=data)
        elif node.type in READ:
            self.add(node, parent, "queued")
        elif node.type == "foreach":  # a step for each item
            try:
                found = items(data, int(node.value) if node.value else None)
            except ValueError as error:
                return self.add(node, parent, "failed", input=data[:MAX_BYTES], error=str(error))
            for item in found:
                self.add(node, parent, "done", output=item)
            if not found:
                self.add(node, parent, "skipped")
        elif self.graph.holds(node.id):
            if node.value == ON_TRIGGER and self.conn.execute("SELECT count(*) AS n FROM held WHERE workflow_id = %s AND node_id = %s",
                                                              (self.run["workflow_id"], node.id)).fetchone()["n"] >= MAX_HELD:
                return self.add(node, parent, "failed", input=data, error=t("{count} items already wait for the trigger.", count=MAX_HELD))
            self.hold(node, data)
            self.add(node, parent, "done", output=data)
        elif self.graph.gathers(node):
            self.add(node, parent, "waiting", input="" if node.type in ("tojson", "collect") else data)
            key = next(reversed(self.steps))
            # A source nothing starts is read when it is needed.
            for source in {e.source for e in self.graph.inputs(node.id) if not e.fires or node.type == "tojson"}:
                if (found := self.node(source)).type in READ and self.graph.static(found) and not found.off:
                    self.add(found, key, "queued")
        elif len(data.encode()) > MAX_BYTES:
            self.add(node, parent, "failed", input=data, error=t("Text over 900 kB."))
        else:
            self.add(node, parent, "queued", input=data)

    def hold(self, node: Node, data: str) -> None:
        """Keeps the data until the delay is over, or the trigger comes."""
        minutes = None if node.value == ON_TRIGGER else node.minutes()
        self.conn.execute("""INSERT INTO held (workflow_id, node_id, content, due_at)
                             VALUES (%s, %s, %s, coalesce(now() + make_interval(mins => %s::int), 'infinity'))""",
                          (self.run["workflow_id"], node.id, Jsonb({
                              "text": data, "context": self.run["context"], "ancestors": self.run["ancestors"]}),
                           minutes))

    def release(self, node: Node, parent: str) -> None:
        """What a "collect" holds leaves now. What the cable brings does not matter."""
        self.conn.execute("UPDATE held SET due_at = now() WHERE workflow_id = %s AND node_id = %s", (self.run["workflow_id"], node.id))
        self.add(node, parent, "done", branch=NOW)

    def advance(self) -> None:
        """As far as possible."""
        with self.conn.pipeline():  # hundreds of steps, without waiting for the database at each one
            moved = True
            while moved:
                while self.arrived:
                    self.follow(self.arrived.popleft())
                # Everything that can arrive now has. One at a time, a union last: what it starts comes before the others.
                moved = any(self.complete(s) for s in chain(self.waiting.values(), self.unions.values()))
            self.close()

    def follow(self, step: dict) -> None:
        """Starts what the cables of a step lead to."""
        if self.graph.holds(step["node_id"]) and step["node_id"] != self.run["source"]:
            return  # the rest leaves later
        if self.fetched_for_union(step):
            return  # read for a union, a source nothing starts does not start its other cables
        started = self.after.setdefault(step["key"], set())
        for edge in self.leaving(step["node_id"], self.output_of(step)):
            target, now = self.node(edge.target), edge.input == NOW
            if now and target.off or (target.id, now) in started or self.joined(target.id, step):
                continue
            if now:
                self.release(target, step["key"])
            else:
                self.activate(target, step["key"], step["output"])
            started.add((target.id, now))

    def close(self) -> None:
        """The status of the run."""
        found = {s["status"] for s in self.steps.values()}
        # A union still waiting when nothing runs was waiting for a failed step.
        status = "running" if found & {"queued", "sent"} else "failed" if found & {"failed", "waiting"} else "done"
        self.conn.execute("""UPDATE runs SET status = %s, finished_at = CASE WHEN %s = 'running' THEN NULL ELSE now() END
                             WHERE id = %s""", (status, status, self.run["id"]))

    def complete(self, step: dict) -> bool:
        if not (answer := self.gather(step)):
            return False
        node, branch = self.node(step["node_id"]), ""
        if node.type == "if" and answer.status == "done":
            answer, branch = Answer(result=step["input"]), answer.result
            if not any(e.source == node.id and e.output == branch for e in self.graph.edges):
                answer.status = "skipped"  # nothing on this side
        if node.type == "action" and answer.status == "done":
            self.conn.execute("UPDATE steps SET status = 'queued', output = %s WHERE run_id = %s AND key = %s", (answer.result, self.run["id"], step["key"]))
            step |= {"status": "queued", "output": answer.result}
            self.sort(step)
            return True
        self.conn.execute("""UPDATE steps SET status = %s, output = %s, error = %s, branch = %s, finished_at = clock_timestamp()
                             WHERE run_id = %s AND key = %s""", (answer.status, answer.result, answer.error, branch, self.run["id"], step["key"]))
        step |= {"status": answer.status, "output": answer.result, "branch": branch}
        self.sort(step)
        return True

    def joined(self, node_id: str, by: dict) -> bool:
        """An object, or a "collect", is made once: the cables that reach it later are waited for."""
        node, trail = self.node(node_id), self.trail(by)
        if node.collects_items:
            trail = trail[:-1]
        elif node.type != "tojson" or node.off:
            return False
        return any(s["node_id"] == node_id for s in self.at.get(trail, ()))

    def trail(self, step: dict) -> tuple[str, ...]:
        """The items a step works on: one for each "for each" it is in. A "collect" comes out of the last."""
        todo = []
        while step["key"] not in self.trails:
            todo.append(step)
            if not step["parent"]:
                break
            step = self.steps[step["parent"]]
        for one in reversed(todo):
            before = self.trails[one["parent"]] if one["parent"] else ()
            node = self.node(one["node_id"])
            self.trails[one["key"]] = (*before, one["key"]) if node.type == "foreach" and not node.off else before[:-1] if node.collects_items else before
        return self.trails[todo[0]["key"] if todo else step["key"]]

    def around(self, step: dict, node_id: str | None = None) -> list[dict]:
        """The steps it can depend on, of one node or of all: not those of the other items."""
        if not (mine := self.trail(step)):
            return self.under[()] if node_id is None else self.of.get(node_id, [])
        found = [*chain.from_iterable(self.at.get(mine[:depth], ()) for depth in range(len(mine))), *self.under[mine]]
        return sorted((s for s in found if node_id in (None, s["node_id"])), key=lambda s: s["place"])

    def output_of(self, step: dict) -> str:
        """The output by which it leaves."""
        return self.run["output"] if step["node_id"] == self.run["source"] else step["branch"]

    def fetched_for_union(self, step: dict) -> bool:
        return bool(step["parent"]) and self.graph.static(self.node(step["node_id"]))

    def gather(self, step: dict) -> Answer | None:
        """What a node that waits for its cables gives; None when it must still wait."""
        node = self.node(step["node_id"])
        try:
            return {"union": self.union, "collect": self.collect, "if": self.choose, "math": self.calculate, "keyvalue": self.key_value, "tojson": self.to_json, "action": self.fields, **dict.fromkeys(TEXT, self.rework)}[node.type](step, node)
        except Later:
            return None
        except ValueError as error:
            return Answer("failed", error=str(error))

    def union(self, step: dict, node: Node) -> Answer:
        trigger = self.origin(self.steps[step["parent"]])
        parts = {trigger.id: (trigger, step["input"])}
        for edge in self.graph.inputs(node.id):
            if not edge.fires and edge.source not in parts and (found := self.brought(step, edge)) and found[0].id not in parts:
                parts[found[0].id] = found
        return Answer(result=merge(list(parts.values())))

    def collect(self, step: dict, node: Node) -> Answer:
        """What reached it, in the order of the items. What was stopped on the way is left out; what failed is waited for."""
        inputs = self.graph.inputs(node.id)
        if any(self.expected(e.source, step) for e in inputs):  # first: it is asked again after each item
            raise Later
        around, trail, found = self.around(step), self.trail(step), []
        for index, edge in enumerate(inputs):
            if any(s["status"] == "failed" and edge.source in self.reach(s["node_id"]) for s in around):
                raise Later
            found += [([int(key.partition("~")[2] or 1) for key in self.trail(s)], index, s["output"]) for s in around
                      if s["node_id"] == edge.source and s["status"] == "done" and self.output_of(s) == edge.output and self.trail(s)[:-1] == trail]
        return Answer(result=together([text for *_, text in sorted(found, key=lambda f: f[:2])], node))

    def choose(self, step: dict, node: Node) -> Answer:
        """The output an "if" takes."""
        field = node.params.get("field", "")
        found = self.run["context"].get(field, "") if field else step["input"]
        wanted = self.given(step, node, "value") or "" if "value" in node.inputs else ""
        return Answer(result="true" if meets(node.value, found, wanted, bool(field)) else "false")

    def calculate(self, step: dict, node: Node) -> Answer:
        return Answer(result=calculate(node.value, step["input"], self.given(step, node, "value") or ""))

    def rework(self, step: dict, node: Node) -> Answer:
        given = {name: self.given(step, node, name) for name in node.inputs if name}
        found = None if None in given.values() else rework(node.type, node.value, step["input"], given)
        return Answer("skipped") if found is None else Answer(result=found)

    def key_value(self, step: dict, node: Node) -> Answer:
        given = {name: self.given(step, node, name) for name in node.inputs if name}
        if not (key := (given["key"] or "").strip()):
            raise ValueError(t("Missing key."))
        found = key_value(node.value, step["input"], key, given.get("value") or "")
        return Answer("skipped") if found is None else Answer(result=found)

    def fields(self, step: dict, node: Node) -> Answer:
        """The fields of an action that come by a cable: they wait in its output until it is sent."""
        found = {e.input.removeprefix(SET): self.brought(step, e) for e in self.graph.inputs(node.id) if not e.fires}
        return Answer(result=json.dumps({name: value[1] for name, value in found.items() if value}))

    def to_json(self, step: dict, node: Node) -> Answer:
        """A single object. A pair whose key or value will not come, stopped by an "if" for example, is left out."""
        found = {}
        for key, value in [(self.given(step, node, f"key{n}"), self.given(step, node, f"value{n}")) for n in node.pairs]:
            if key is None or value is None:
                continue
            if not key.strip():
                raise ValueError(t("Missing key."))
            found[key.strip()] = as_value(value)
        return Answer(result="{" + ", ".join(f"{json.dumps(key, ensure_ascii=False)}: {value}" for key, value in found.items()) + "}")

    def given(self, step: dict, node: Node, name: str) -> str | None:
        """What a cable brings to this socket, or else what was typed."""
        edge = next((e for e in self.graph.inputs(node.id) if e.input == name), None)
        if not edge:
            typed = node.params.get(name, "")
            if node.type in TEXT:  # typed on a single line
                typed = typed.replace("\\n", "\n").replace("\\t", "\t")
            return fill(typed, self.run["context"])
        found = self.brought(step, edge)
        return found and found[1]

    def brought(self, step: dict, edge: Edge) -> tuple[Node, str] | None:
        """What comes by a cable, and the node it comes from; None when nothing will. Later when it must still wait."""
        node, source = self.node(step["node_id"]), self.node(edge.source)
        mine = self.around(step, source.id)
        if self.graph.static(source) and source.id != self.run["source"]:
            if source.off:
                return None
            if source.type not in READ:
                return source, source.value
            mine = [s for s in mine if s["parent"] == step["key"]]
            if any(s["status"] != "done" for s in mine):
                raise Later
        elif source.id not in self.path or source.id == self.run["source"] and edge.output != self.run["output"]:
            return None  # comes from another start: will not arrive
        elif node.type != "union" and self.graph.holds(source.id) and source.id != self.run["source"]:
            return None  # leaves later
        done, expected = [s for s in mine if s["status"] == "done" and self.output_of(s) == edge.output], self.expected(source.id, step)
        # An "if" that left by its other output counts as held back.
        if not done and not expected and (self.held_back(source.id, step) or any(s["status"] == "done" for s in mine)):
            return None
        if node.wait and (not done or expected):
            raise Later
        return (self.origin(done[-1]), done[-1]["output"]) if done else None

    def origin(self, step: dict) -> Node:
        """Where the data of a step comes from: an "if", a preview, or a node that is off, only lets it through."""
        while (node := self.node(step["node_id"])).type in ("if", "preview") or node.off and step["parent"]:
            step = self.steps[step["parent"]]
        return node

    def held_back(self, node_id: str, step: dict) -> bool:
        """Did something stop what led to this node, or an "if" take its other output?"""
        return any(s["status"] == "skipped" and node_id in self.reach(s["node_id"])
                   or s["branch"] and node_id != s["node_id"] and node_id in self.reach(s["node_id"], "false" if s["branch"] == "true" else "true")
                   for s in self.around(step))

    def expected(self, node_id: str, waiting: dict) -> bool:
        """Does a step in progress still lead to this node?"""
        around = self.around(waiting) if self.trail(waiting) else chain(self.sent.values(), self.waiting.values(), self.unions.values())
        return any(s["status"] in ("waiting", "queued", "sent") and s is not waiting
                   and node_id in self.reach(s["node_id"], self.run["output"] if s["node_id"] == self.run["source"] else None) for s in around)


def fire_due() -> None:
    """After an outage, a missed time leaves once, then the rhythm resumes."""
    while True:
        with db.pool.connection() as conn:
            due = conn.execute(
                """SELECT t.*, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                   WHERE t.next_at <= now() ORDER BY t.next_at LIMIT 1 FOR UPDATE OF t SKIP LOCKED""").fetchone()
            if not due:
                return
            found = [None]
            if due["type"] == "event":
                node, now = calendars.node_of(due), datetime.now(timezone.utc)
                found, at = calendars.due(conn, node, due["value"], due["next_at"], now), calendars.next_at(conn, node, due["value"], now)
            else:
                at = next_time("cron", due["value"]) if due["type"] == "cron" else None
            conn.execute("UPDATE triggers SET next_at = %s WHERE workflow_id = %s AND node_id = %s AND value = %s",
                         (at, due["workflow_id"], due["node_id"], due["value"]))
            for event in found:
                given = event and {"signal": due["value"], "output": event["content"]["text"], "context": variables([event["content"]]), "event": f"{due['value']}:{event['key']}"}
                start_run(conn, due["workflow_id"], due["graph"], due["node_id"], **given or {})


def send_queued() -> None:
    """Hands the queued steps to their tools, and reads the sources. A Kafka message is sent again when the program stops
    between the message and the database: the tool knows it by its id."""
    while True:
        job = None
        with db.pool.connection() as conn:
            step = conn.execute(
                """SELECT s.run_id::text, s.key, s.node_id, s.input, s.output, r.graph, r.context FROM steps s JOIN runs r ON r.id = s.run_id
                   WHERE s.status = 'queued' AND r.status = 'running' AND (s.retry_at IS NULL OR s.retry_at <= now())
                   ORDER BY s.created_at, s.key LIMIT 1 FOR UPDATE OF s SKIP LOCKED""").fetchone()
            if not step:
                return
            node = Graph.model_validate(step["graph"]).node(step["node_id"])
            try:
                target = READER if node.type in READ else (config.AGENTS if node.type == "agent" else config.ACTIONS).get(node.value)
                if not target:
                    raise ValueError(t("no longer configured"))
                job = Job(f"{step['run_id']}:{step['key']}", node, target, step["input"], step["context"], json.loads(step["output"] or "{}") if node.type == "action" else {})
                if is_kafka := target.kind == "kafka":
                    tools.send(job)
            except ERRORS as problem:
                settle(conn, step["run_id"], step["key"], Answer("failed", error=f"{node.value}: {problem or type(problem).__name__}"))
                continue
            conn.execute("UPDATE steps SET status = 'sent', remote = %s, sent_at = now() WHERE run_id = %s AND key = %s",
                         (is_kafka, step["run_id"], step["key"]))
        if not is_kafka:
            runner.submit(job)


def expire() -> None:
    for step in db.query(f"""SELECT run_id::text, key FROM steps
                             WHERE status = 'sent' AND remote AND sent_at < now() - interval '{REMOTE_TIMEOUT}'"""):
        with db.pool.connection() as conn:
            settle(conn, step["run_id"], step["key"], Answer("failed", error=t("No answer in 24 h.")))


def forget() -> None:
    """The old signals, and the old runs with their steps. The editor shows the last runs of each workflow: these stay."""
    db.query(f"DELETE FROM signals WHERE received_at < now() - interval '{KEEP_SIGNALS}'")
    db.query("""DELETE FROM runs WHERE status <> 'running' AND created_at < now() - make_interval(days => %s) AND id NOT IN (
                SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY workflow_id ORDER BY created_at DESC) AS place FROM runs) r WHERE place <= %s)""",
             config.KEEP_DAYS, SHOWN)


def fail_interrupted() -> None:
    """At start: what was running in the previous process stopped with it. Not run again, it may have done half of its work; reading does nothing, it is done again."""
    db.query("""UPDATE steps SET status = 'queued' FROM runs r, jsonb_array_elements(r.graph->'nodes') n(node)
                WHERE r.id = run_id AND steps.status = 'sent' AND NOT remote AND n.node->>'id' = node_id AND n.node->>'type' = ANY(%s)""", list(READ))
    for step in db.query("SELECT run_id::text, key FROM steps WHERE status = 'sent' AND NOT remote"):
        with db.pool.connection() as conn:
            settle(conn, step["run_id"], step["key"], Answer("failed", error=t("Interrupted by a restart.")))


def settle(conn, run_id: str, key: str, answer: Answer) -> dict | None:
    """Saves the result of a step and goes on. An answer that comes after a failure resumes the workflow where it stopped."""
    run = conn.execute("SELECT *, id::text FROM runs WHERE id = %s FOR UPDATE", (run_id,)).fetchone()
    if not run or run["status"] == "cancelled":
        return run
    node = next((n for n in run["graph"]["nodes"] if n["id"] == key.split("~")[0]), {})
    if answer.status == "done" and node.get("type") == "action" and node.get("value") in config.ACTIONS and config.ACTIONS[node["value"]].passes:
        answer.result = conn.execute("SELECT input FROM steps WHERE run_id = %s AND key = %s", (run_id, key)).fetchone()["input"]
    changed = conn.execute(
        """UPDATE steps SET status = %s, output = %s, error = %s, url = %s, finished_at = clock_timestamp()
           WHERE run_id = %s AND key = %s AND status IN ('queued', 'sent', 'failed')""",
        (answer.status, answer.result, answer.error, answer.url, run_id, key)).rowcount
    if changed:
        Progress(conn, run, Graph.model_validate(run["graph"])).advance()
    return run


def on_answer(job: Job, answer: Answer | None) -> None:
    if answer is None:
        run_id, key = job.id.split(":")
        db.query("UPDATE steps SET remote = true WHERE run_id = %s AND key = %s", run_id, key)
    elif answer.status != tools.UNREACHABLE:
        finish(job.id, answer)
    elif not db.query(f"""UPDATE steps SET status = 'queued', retry_at = now() + interval '{RETRY_EVERY}'
                          WHERE run_id = %s AND key = %s AND status = 'sent' AND created_at > now() - interval '{RETRY_FOR}'
                          RETURNING 1""", *job.id.split(":")):
        answer.status = "failed"
        finish(job.id, answer)


def on_finished(content: dict) -> None:
    """A tool announces its end: {id, status, result, error, url}. An agent Tisserin did not start gives its name: {agent, id, …}."""
    if not isinstance(content, dict):
        raise ValueError("a JSON object is expected")
    finish(str(content.get("id") or uuid.uuid4()), tools.parse_answer(content), str(content.get("agent") or ""))


def finish(event: str, answer: Answer, agent: str = "") -> None:
    """The rest of its workflow, and the workflows this agent starts."""
    with db.pool.connection() as conn:
        ancestors: list[int] = []
        if found := STEP.fullmatch(event):
            try:
                uuid.UUID(found[1])
            except ValueError:
                return
            run = settle(conn, *found.groups(), answer)
            if not run:
                return
            node = Graph.model_validate(run["graph"]).node(found[2].split("~")[0]) if any(
                n["id"] == found[2].split("~")[0] for n in run["graph"]["nodes"]) else None
            if not node or run["status"] == "cancelled":
                return
            agent, ancestors = node.value if node.type == "agent" else "", [*run["ancestors"], run["workflow_id"]]
        if agent and answer.status == "done":
            for trigger in conn.execute(
                    """SELECT t.workflow_id, t.node_id, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                       WHERE t.type = 'agent' AND t.value = %s AND t.workflow_id <> ALL(%s::bigint[])""", (agent, ancestors)).fetchall():
                start_run(conn, trigger["workflow_id"], trigger["graph"], trigger["node_id"], output=answer.result,
                          event=event, url=answer.url, ancestors=ancestors)
    clock.wake.set()


def mark_ended(conn, signal: dict) -> None:
    """An alert over before it leaves is still sent, and says so."""
    seen = variables([signal])
    conn.execute("""UPDATE held SET content = content || jsonb_build_object('ended', %s::text)
                    WHERE content->'context'->>'rule' = %s AND content->'context'->>'labels' IS NOT DISTINCT FROM %s
                    AND content->'context'->>'status' = %s""", (signal["at"], seen["rule"], seen.get("labels"), FIRING))


def fire_held() -> None:
    """What a "collect" holds leaves together, once the first arrived has waited, or when its trigger comes."""
    while True:
        with db.pool.connection() as conn:
            due = conn.execute("""SELECT h.*, w.graph FROM held h JOIN workflows w ON w.id = h.workflow_id
                                  WHERE h.due_at <= now() ORDER BY h.due_at, h.id LIMIT 1 FOR UPDATE OF w""").fetchone()
            if not due:
                return
            rows = conn.execute("""DELETE FROM held WHERE workflow_id = %s AND node_id = %s
                                   RETURNING id, content""", (due["workflow_id"], due["node_id"])).fetchall()
            found = [r["content"] for r in sorted(rows, key=lambda r: r["id"])]
            node = next((n for n in Graph.model_validate(due["graph"]).nodes if n.id == due["node_id"]), None)
            if not found or not node:
                continue
            texts = [c["text"] + (f"\n{said('Resolved since {at}', at=c['ended'])}" if c.get("ended") else "") for c in found]
            known: dict[str, dict[str, None]] = {}
            for content in found:
                for name, value in content["context"].items():
                    known.setdefault(name, {})[value] = None
            start_run(conn, due["workflow_id"], due["graph"], due["node_id"],
                      output=together(texts, node),
                      context={name: "|".join(v) for name, v in known.items()},
                      ancestors=sorted({a for c in found for a in c["ancestors"]}))


def understood(body: object, fields: dict[str, str]) -> dict:
    """The {name: path} read in what an application sent in its own words, and the text that goes to the next node."""
    found = {field: pick(body, path.strip()) for field, path in fields.items()}
    text = found.pop("text", "") or (body if isinstance(body, str) else body.get("text") if isinstance(body, dict) else "")
    text = text if text and isinstance(text, str) else json.dumps(text or body, ensure_ascii=False, indent=2)
    content = json.dumps({**found, "at": datetime.now(timezone.utc).isoformat(), "text": text}, ensure_ascii=False)
    # Postgres refuses these characters.
    return json.loads(content.replace("\\u0000", "").encode("utf-8", "replace"))


def on_message(name: str, body: object, event: str = "") -> int:
    """An application announced something: the fields its signal declares are read in what it sent."""
    content = understood(body, config.SIGNALS[name].fields)
    return on_signal(name, {**content, "id": str(content.get("id") or event or uuid.uuid4())})


def on_topic(topic: str, partition: int, offset: int, body: object) -> None:
    """A message of a topic starts the enabled workflows that read it, each with its own fields. The place reached is saved with
    the runs: a message starts them once."""
    with db.pool.connection() as conn:
        if not conn.execute("UPDATE places SET next = %s WHERE topic = %s AND partition = %s AND next <= %s",
                            (offset + 1, topic, partition, offset)).rowcount:
            return
        for trigger in conn.execute("""SELECT t.workflow_id, t.node_id, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                                       WHERE t.type = 'kafka' AND t.value = %s""", (topic,)).fetchall():
            message = understood(body, Graph.model_validate(trigger["graph"]).node(trigger["node_id"]).params)
            start_run(conn, trigger["workflow_id"], trigger["graph"], trigger["node_id"], output=message["text"], context=variables([message]))
    clock.wake.set()


def on_signal(name: str, signal: dict) -> int:
    """Starts the enabled workflows that wait for it, and says how many. Read again, it starts nothing."""
    with db.pool.connection() as conn:
        if not conn.execute("""INSERT INTO signals (name, id, content) VALUES (%s, %s, %s)
                               ON CONFLICT DO NOTHING RETURNING id""", (name, signal["id"], Jsonb(signal))).fetchone():
            return 0
        is_alert, started = name == ALERT, 0
        if is_alert and signal["status"] == RESOLVED:
            mark_ended(conn, signal)
        for trigger in conn.execute(
                """SELECT t.workflow_id, t.node_id, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                   WHERE t.type = 'signal' AND t.value = %s OR t.type = 'alert' AND t.value = %s""",
                (name, signal["status"] if is_alert else None)).fetchall():
            node = Graph.model_validate(trigger["graph"]).node(trigger["node_id"])
            if node.type == "alert" and not node.awaits(signal):
                continue
            started += bool(start_run(conn, trigger["workflow_id"], trigger["graph"], node.id, output=signal["text"],
                                      signal=signal["status"] if node.type == "alert" else "", context=variables([signal])))
        conn.execute("UPDATE signals SET workflows = %s WHERE name = %s AND id = %s", (started, name, signal["id"]))
    if not started:
        log.warning("signal %s (%s) received, no enabled workflow waits for it", name, signal["id"])
    clock.wake.set()
    return started


def last_signal(node: Node, output: str) -> dict | None:
    """The last signal received that would have started this node."""
    if node.type == "kafka":
        found = kafka.last_message(node.value)
        return found and understood(found["message"], node.params)
    if node.type == "signal":
        found = db.one("SELECT content FROM signals WHERE name = %s ORDER BY received_at DESC LIMIT 1", node.value)
        return found and found["content"]
    rows = db.query("SELECT content FROM signals WHERE name = %s AND content->>'status' = %s ORDER BY received_at DESC LIMIT 1000", ALERT, output)
    return next((r["content"] for r in rows if node.awaits(r["content"])), None)


class Clock(threading.Thread):
    """Every 5 s, or as soon as there is something to send. The calendars have their own: a slow one delays nothing."""

    def __init__(self, name: str = "clock", seconds: int = 5, tasks: tuple = ()) -> None:
        super().__init__(name=name, daemon=True)
        self.seconds, self.tasks = seconds, tasks or (fire_due, fire_held, send_queued, expire)
        self.wake, self.stopping = threading.Event(), False

    def run(self) -> None:
        while not self.stopping:
            for task in self.tasks:
                try:
                    task()
                except Exception:
                    log.exception(task.__name__)
            self.wake.wait(self.seconds)
            self.wake.clear()


clock: Clock
runner: tools.Runner
