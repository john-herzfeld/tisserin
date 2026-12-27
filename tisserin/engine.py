"""Runs the workflows: what arrives in the inbox, times, going from node to node. It never talks to the outside: it orders tasks."""
import json
import logging
from collections import deque
from datetime import datetime, timezone
from functools import cache
from itertools import chain

from psycopg.types.json import Jsonb

from psycopg import InterfaceError, OperationalError

from . import calendars, calls, config, db, failures, orders, queues, watches
from .config import ALERT
from .graph import ANY, ASSEMBLED, FAILED, FIELDS, FINISHED, FIRING, MAX_HELD, NOW, ON_TRIGGER, READ, RECOVERED, RESOLVED, SET, SUCCEEDED, TEXT, TIMES, Edge, Graph, Node, as_value, calculate, holds_something, items, key_value, meets, merge, next_time, rework, timestamp, together
from .i18n import said, t
from .queues import Answer, parse_answer
from .service import Service
from .texts import MAX_BYTES, fill, pick, variables
from .triggers import STEP, understood

log = logging.getLogger("tisserin.engine")
# A tool that never answers: the run does not stay open forever.
REMOTE_TIMEOUT = "24 hours"
KEEP_SIGNALS = "30 days"


def upgrade() -> None:
    """Workflows saved with nodes that changed since are saved again."""
    with db.pool.connection() as conn:
        for row in conn.execute("""SELECT id, graph FROM workflows WHERE graph->'nodes' @> '[{"type": "filter"}]' OR graph->'nodes' @> '[{"type": "group"}]' FOR UPDATE""").fetchall():
            conn.execute("UPDATE workflows SET graph = %s WHERE id = %s", (Jsonb(Graph.model_validate(row["graph"]).stored()), row["id"]))


def start_run(conn, workflow_id: int, graph: dict, source: str, *, signal: str = "", output: str | None = None,
              context: dict[str, str] | None = None, event: str | None = None, url: str = "", ancestors: list[int] = (), problem: str = "") -> str | None:
    """The run created; None when it exists already, or when an "if" stops it at once: it would have nothing to show.
    output: the data of the start, when it is known (signal received, answer of an agent); context: what the {{names}} are worth;
    problem: why the start itself failed."""
    run = conn.execute(
        """INSERT INTO runs (workflow_id, source, output, graph, context, ancestors, event) VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT DO NOTHING RETURNING id::text, workflow_id, source, output, context, ancestors""",
        (workflow_id, source, signal, Jsonb(graph), Jsonb(context or {}), list(ancestors), event)).fetchone()
    if not run:
        return None
    progress = begin(conn, run, Graph.model_validate(graph), output, url, problem)
    if all(s["status"] == "skipped" for s in progress.steps.values() if s["node_id"] != source) and len(progress.steps) > 1:
        conn.execute("DELETE FROM runs WHERE id = %s", (run["id"],))
        return None
    return run["id"]


def begin(conn, run: dict, graph: Graph, output: str | None, url: str = "", problem: str = "") -> "Progress":
    source = graph.node(run["source"])
    progress = Progress(conn, run, graph)
    if source.type in TIMES:
        output = timestamp()
    elif source.type == "button" or source.type == "in" and output is None:
        output = ""  # it only starts
    if problem:
        progress.add(source, "", "failed", error=problem)
    elif output is None:
        progress.activate(source)
    else:
        progress.add(source, "", "done", output=output, url=url)
    progress.advance()
    return progress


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
        self.sent: dict[str, dict] = {}  # an answer will come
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
        elif status == "sent":
            self.sent[key] = step

    def add(self, node: Node, parent: str, status: str, *, input: str = "", output: str = "", error: str = "",
            url: str = "", branch: str = "") -> None:
        times = len(self.of.get(node.id, ()))
        key = f"{node.id}~{times + 1}" if times else node.id
        if status == "sent" and (problem := self.order(node, key, input)):
            status, error = "failed", problem
        self.conn.execute(
            """INSERT INTO steps (run_id, key, node_id, parent, status, input, output, error, url, branch, created_at, sent_at, finished_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp(), now(), CASE WHEN %s IN ('done', 'failed', 'skipped') THEN clock_timestamp() END)""",
            (self.run["id"], key, node.id, parent, status, input, output, error, url, branch, status))
        self.keep({"key": key, "node_id": node.id, "parent": parent, "status": status, "input": input, "output": output, "branch": branch})

    def order(self, node: Node, key: str, text: str, brought: dict[str, str] | None = None) -> str:
        """Asks the workers to do a step, or for a run of another workflow. What is wrong, or ""."""
        if node.type == "call":
            calls.order(self.conn, self.run["id"], key, node, text, brought or {})
            return ""
        try:
            task, light = orders.prepare(f"{self.run['id']}:{key}", self.run["id"], node, text, self.run["context"], brought or {})
            if node.type == "http":  # what is sent, without its headers; "read" is needed when the answer comes later
                self.conn.execute("UPDATE steps SET input = %s WHERE run_id = %s AND key = %s",
                                  (json.dumps({"method": task.name, "url": task.params["url"], "body": as_shown(task.text), "read": task.params["read"]}, ensure_ascii=False), self.run["id"], key))
            queues.order(self.conn, task, light, share=f"workflow:{self.run['workflow_id']}")
        except ValueError as problem:
            return f"{node.value}: {problem}"
        return ""

    def activate(self, node: Node, parent: str = "", data: str = "") -> None:
        """A cable starts this node, and brings its data."""
        if node.off and node.type == "call":  # by each of its exits
            for output in sorted({e.output for e in self.graph.edges if e.source == node.id} - {FAILED}) or [""]:
                self.add(node, parent, "done", output=data, branch=output)
        elif node.off:
            self.add(node, parent, "done", output=data, branch="true" if node.type == "if" else "")
        elif node.type in ("prompt", "text", "integer", "json", "schema"):
            self.add(node, parent, "done", output=node.value)
        elif node.type in ("preview", "out"):
            self.add(node, parent, "done", output=data)
        elif node.type in READ and not self.graph.gathers(node):
            self.add(node, parent, "sent")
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
            self.add(node, parent, "waiting", input="" if node.type in (*ASSEMBLED, "collect") else data)
            key = next(reversed(self.steps))
            # A source nothing starts is read when it is needed.
            for source in {e.source for e in self.graph.inputs(node.id) if not e.fires or node.type in ASSEMBLED}:
                if (found := self.node(source)).type in READ and self.graph.static(found) and not found.off:
                    self.add(found, key, "sent")
        elif len(data.encode()) > MAX_BYTES:
            self.add(node, parent, "failed", input=data, error=t("Text over 900 kB."))
        else:
            self.add(node, parent, "sent", input=data)

    def retry(self, node_id: str) -> None:
        """Does what failed at this node again, with the same input. What was waiting for it then goes on."""
        node = self.node(node_id)
        gathers = self.graph.gathers(node)  # its fields are read again from its cables
        with self.conn.pipeline():
            for step in [s for s in self.of.get(node_id, ()) if s["status"] == "failed" and len(s["input"].encode()) <= MAX_BYTES]:
                problem = "" if gathers else self.order(node, step["key"], step["input"])
                status = "failed" if problem else "waiting" if gathers else "sent"
                self.conn.execute("""UPDATE steps SET status = %s, output = '', error = %s, url = '', sent_at = now(), finished_at = CASE WHEN %s = 'failed' THEN clock_timestamp() END
                                     WHERE run_id = %s AND key = %s""", (status, problem, status, self.run["id"], step["key"]))
                step |= {"status": status, "output": ""}
                self.sort(step)
        self.advance()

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
        queues.ring(self.conn)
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
        status = "running" if "sent" in found else "failed" if found & {"failed", "waiting"} else "done"
        self.conn.execute("""UPDATE runs SET status = %s, finished_at = CASE WHEN %s = 'running' THEN NULL ELSE now() END
                             WHERE id = %s""", (status, status, self.run["id"]))
        if status != "running":
            ended(self.conn, self.run["id"], self.run["workflow_id"], status)

    def complete(self, step: dict) -> bool:
        if not (answer := self.gather(step)):
            return False
        node, branch = self.node(step["node_id"]), ""
        if node.type == "if" and answer.status == "done":
            answer, branch = Answer(result=step["input"]), answer.result
            if not any(e.source == node.id and e.output == branch for e in self.graph.edges):
                answer.status = "skipped"  # nothing on this side
        if node.type in (*FIELDS, "http") and answer.status == "done":
            if problem := self.order(node, step["key"], step["input"], json.loads(answer.result)):
                answer = Answer("failed", error=problem)
            else:
                self.conn.execute("UPDATE steps SET status = 'sent', sent_at = now() WHERE run_id = %s AND key = %s", (self.run["id"], step["key"]))
                step["status"] = "sent"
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
        elif node.type not in ASSEMBLED or node.off:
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
            return {"union": self.union, "collect": self.collect, "if": self.choose, "math": self.calculate, "bool": self.presence, "keyvalue": self.key_value, "tojson": self.to_json, "http": self.request, **dict.fromkeys(FIELDS, self.fields), **dict.fromkeys(TEXT, self.rework)}[node.type](step, node)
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

    def presence(self, step: dict, node: Node) -> Answer:
        """1 when its data came and is not empty, 0 otherwise: what will not come is waited for no longer."""
        return Answer(result="1" if holds_something(self.given(step, node, "value")) else "0")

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
        """The fields of an action or a query that come by a cable: they wait in its output until it is sent."""
        found = {e.input.removeprefix(SET): self.brought(step, e) for e in self.graph.inputs(node.id) if not e.fires}
        return Answer(result=json.dumps({name: value[1] if value else "" for name, value in found.items()}))

    def request(self, step: dict, node: Node) -> Answer:
        """What cables bring to a request. It is not sent when something it was to hold will not come."""
        found, inputs = {}, self.graph.inputs(node.id)
        for edge in inputs:
            value = self.brought(step, edge)
            if edge.input and value is None:
                return Answer("skipped")
            found[edge.input] = value and value[1]
        return Answer(result=json.dumps({name: value for name, value in found.items() if name}))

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
                return source, self.run["context"].get(f"in:{source.id}", "") if source.type == "in" else source.value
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
                   or self.node(s["node_id"]).type == "call" and s["status"] == "done" and node_id != s["node_id"] and any(node_id in self.reach(s["node_id"], output) for output in self.not_taken(s))
                   or s["branch"] and self.node(s["node_id"]).type != "call" and node_id != s["node_id"] and node_id in self.reach(s["node_id"], "false" if s["branch"] == "true" else "true")
                   for s in self.around(step))

    def not_taken(self, step: dict) -> set[str]:
        """The outputs of a call by which nothing left."""
        return {e.output for e in self.graph.edges if e.source == step["node_id"]} - {s["branch"] for s in self.of[step["node_id"]] if s["parent"] == step["parent"]}

    def came_back(self, key: str, answers: list[tuple[str, str]], status: str = "done", error: str = "", url: str = "") -> None:
        """What a called workflow gave: [(output, data)]. Each one follows its cable, as a step of its own."""
        step = self.steps.get(key)
        if not step or step["status"] not in ("sent", "failed"):
            return
        (branch, output), *others = answers or [("", "")]
        self.conn.execute("""UPDATE steps SET status = %s, output = %s, error = %s, url = %s, branch = %s, finished_at = clock_timestamp()
                             WHERE run_id = %s AND key = %s""", (status, output, error, url, branch, self.run["id"], key))
        step |= {"status": status, "output": output, "branch": branch}
        self.sent.pop(key, None)
        self.sort(step)
        for branch, output in others:
            self.add(self.node(step["node_id"]), step["parent"], "done", output=output, url=url, branch=branch)
        self.advance()

    def expected(self, node_id: str, waiting: dict) -> bool:
        """Does a step in progress still lead to this node?"""
        around = self.around(waiting) if self.trail(waiting) else chain(self.sent.values(), self.waiting.values(), self.unions.values())
        return any(s["status"] in ("waiting", "sent") and s is not waiting
                   and node_id in self.reach(s["node_id"], self.run["output"] if s["node_id"] == self.run["source"] else None) for s in around)


def ended(conn, run_id: str, workflow_id: int, status: str) -> None:
    """For the workflows that wait for the end of another. Dealt with apart: this run may still go on, or not be kept."""
    calls.returned(conn, run_id)
    queues.post(conn, "ended", {"id": run_id, "workflow_id": workflow_id, "status": status}, f"workflow:{workflow_id}")


def launch(conn, workflow_id: int, source: str, **given) -> None:
    queues.post(conn, "launch", {"workflow_id": workflow_id, "source": source, **given}, f"workflow:{workflow_id}")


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
                launch(conn, due["workflow_id"], due["node_id"], **given or {})


def expire() -> None:
    """A tool that said it would answer, and never did."""
    with db.pool.connection() as conn:
        for step in conn.execute(f"""UPDATE steps s SET sent_at = now() WHERE status = 'sent' AND sent_at < now() - interval '{REMOTE_TIMEOUT}'
                                     AND NOT EXISTS (SELECT 1 FROM tasks WHERE id = s.run_id || ':' || s.key)
                                     AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.caller = s.run_id || ':' || s.key AND r.status = 'running') RETURNING run_id::text, key""").fetchall():
            queues.post(conn, "answer", {"id": f"{step['run_id']}:{step['key']}", "status": "failed", "error": t("No answer in 24 h.")}, f"run:{step['run_id']}")


def forget() -> None:
    """The old signals, and the old runs with their steps. The editor shows the last runs of each workflow: these stay."""
    db.query(f"DELETE FROM signals WHERE received_at < now() - interval '{KEEP_SIGNALS}'")
    db.query("""DELETE FROM runs WHERE status <> 'running' AND created_at < now() - make_interval(days => %s) AND id NOT IN (
                SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY workflow_id ORDER BY created_at DESC) AS place FROM runs) r WHERE place <= %s)""",
             config.KEEP_DAYS, config.RUNS_SHOWN)


def as_shown(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return text


def kept(conn, run_id: str, key: str, content: dict) -> Answer:
    """The part an "http" keeps of an answer that came later."""
    sent = conn.execute("SELECT input FROM steps WHERE run_id = %s AND key = %s", (run_id, key)).fetchone()
    try:
        return Answer(result=pick(json.dumps(content, ensure_ascii=False), json.loads(sent["input"])["read"]))
    except ValueError as error:
        return Answer("failed", error=str(error))


def settle(conn, run_id: str, key: str, answer: Answer, content: dict | None = None) -> dict | None:
    """Saves the result of a step and goes on. An answer that comes after a failure resumes the workflow where it stopped."""
    run = conn.execute("SELECT *, id::text FROM runs WHERE id = %s FOR UPDATE", (run_id,)).fetchone()
    if not run or run["status"] == "cancelled":
        return run
    node = next((n for n in run["graph"]["nodes"] if n["id"] == key.split("~")[0]), {})
    if answer.status == "done" and node.get("type") == "http" and content and conn.execute(
            "SELECT 1 FROM steps WHERE run_id = %s AND key = %s AND status IN ('sent', 'failed') AND input <> ''", (run_id, key)).fetchone():
        url, answer = answer.url, kept(conn, run_id, key, content)
        answer.url = url
    if answer.status == "done" and node.get("type") == "action" and node.get("value") in config.ACTIONS and config.ACTIONS[node["value"]].passes:
        answer.result = conn.execute("SELECT input FROM steps WHERE run_id = %s AND key = %s", (run_id, key)).fetchone()["input"]
    changed = conn.execute(
        """UPDATE steps SET status = %s, output = %s, error = %s, url = %s, finished_at = clock_timestamp()
           WHERE run_id = %s AND key = %s AND status IN ('sent', 'failed')""",
        (answer.status, answer.result, answer.error, answer.url, run_id, key)).rowcount
    if changed:
        Progress(conn, run, Graph.model_validate(run["graph"])).advance()
    return run


def finish(conn, event: str, answer: Answer, agent: str = "", content: dict | None = None) -> None:
    """The rest of its workflow, and the workflows this agent starts. content: all that a tool said when it answered later."""
    ancestors: list[int] = []
    if found := STEP.fullmatch(event):
        run = settle(conn, *found.groups(), answer, content)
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
            launch(conn, due["workflow_id"], due["node_id"], output=together(texts, node), context={name: "|".join(v) for name, v in known.items()},
                   ancestors=sorted({a for c in found for a in c["ancestors"]}))


# --- what arrives in the inbox --------------------------------------------------------

def on_run(conn, content: dict) -> None:
    """Someone pressed ▶. The run stays, even when an "if" stops it: it was asked for."""
    run = conn.execute("SELECT *, id::text FROM runs WHERE id = %s AND status = 'running' FOR UPDATE", (content["id"],)).fetchone()
    if run:
        begin(conn, run, Graph.model_validate(run["graph"]), content["text"])


def on_retry(conn, content: dict) -> None:
    """Someone asked for what failed to be done again."""
    run = conn.execute("SELECT *, id::text FROM runs WHERE id = %s AND status IN ('running', 'failed') FOR UPDATE", (content["id"],)).fetchone()
    if run:
        Progress(conn, run, Graph.model_validate(run["graph"])).retry(content["node"])


def on_launch(conn, content: dict) -> None:
    """The time of a workflow has come."""
    workflow = conn.execute("SELECT graph FROM workflows WHERE id = %s AND deleted_at IS NULL", (content["workflow_id"],)).fetchone()
    if workflow and any(n["id"] == content["source"] for n in workflow["graph"]["nodes"]):
        start_run(conn, graph=workflow["graph"], **content)


def on_call(conn, content: dict) -> None:
    """A step calls another workflow: a run of its own, which stays whatever happens in it."""
    caller = conn.execute("SELECT *, id::text FROM runs WHERE id = %s AND status = 'running' FOR UPDATE", (content["run"],)).fetchone()
    if not caller or not conn.execute("SELECT 1 FROM steps WHERE run_id = %s AND key = %s AND status = 'sent'", (content["run"], content["key"])).fetchone():
        return
    called = conn.execute("SELECT id, name, graph, enabled FROM workflows WHERE id::text = %s AND deleted_at IS NULL", (content["workflow"],)).fetchone()
    entry = called and Graph.model_validate(called["graph"]).entry()
    if not entry or not called["enabled"]:
        error = t("{name} is not complete yet.", name=called["name"]) if entry else t("This workflow can no longer be called.")
        failed = any(e["source"] == content["key"].split("~")[0] and e.get("output") == FAILED for e in caller["graph"]["edges"])
        Progress(conn, caller, Graph.model_validate(caller["graph"])).came_back(content["key"], [(FAILED, error)] if failed else [], "done" if failed else "failed", "" if failed else error)
        return
    run = conn.execute("""INSERT INTO runs (workflow_id, source, graph, context, ancestors, caller) VALUES (%s, %s, %s, %s, %s, %s)
                          RETURNING id::text, workflow_id, source, output, context, ancestors""",
                       (called["id"], entry, Jsonb(called["graph"]), Jsonb({f"in:{name}": text for name, text in content["brought"].items()}),
                        [*caller["ancestors"], caller["workflow_id"]], f"{content['run']}:{content['key']}")).fetchone()
    begin(conn, run, Graph.model_validate(called["graph"]), content["text"])


def on_returned(conn, content: dict) -> None:
    """A called workflow ended: the step that waited goes on, even after a failure that was repaired since."""
    run_id, _, key = content["caller"].partition(":")
    caller = conn.execute("SELECT *, id::text FROM runs WHERE id = %s AND status <> 'cancelled' FOR UPDATE", (run_id,)).fetchone()
    called = calls.last(conn, content["caller"])
    if not caller or not called or called["id"] != content["id"] or called["status"] == "running":
        return
    progress, url = Progress(conn, caller, Graph.model_validate(caller["graph"])), calls.address(called["workflow_id"])
    if called["status"] == "done":
        found = calls.results(conn, called)
        has_exit = any(n["type"] == "out" for n in called["graph"]["nodes"])
        progress.came_back(key, found, "done" if found or not has_exit else "skipped", url=url)
    elif any(e.source == key.split("~")[0] and e.output == FAILED for e in progress.graph.edges):
        progress.came_back(key, [(FAILED, failures.message(conn, called["id"], FAILED)["text"])], url=url)
    else:
        error = t("cancelled") if called["status"] == "cancelled" else failures.message(conn, called["id"], FAILED)["error"]
        progress.came_back(key, [], "failed", f"{called['name']}: {error}", url)


def on_later(conn, content: dict) -> None:
    """The tool accepted the work: its time starts now."""
    run_id, key = content["id"].split(":")
    conn.execute("UPDATE steps SET sent_at = now() WHERE run_id = %s AND key = %s AND status = 'sent'", (run_id, key))


def on_answer(conn, content: dict) -> None:
    kind, _, name = content["id"].partition(":")
    if kind == "calendar":
        calendars.on_answer(conn, name, Answer(**{k: v for k, v in content.items() if k != "id"}))
    elif kind == "rows":
        if found := watches.on_answer(conn, name, Answer(**{k: v for k, v in content.items() if k != "id"})):
            start_run(conn, **found)
    else:
        finish(conn, content["id"], parse_answer(content))


def on_finished(conn, content: dict) -> None:
    finish(conn, content["id"], parse_answer(content), str(content.get("agent") or ""), content)


def on_topic(conn, content: dict) -> None:
    """A message of a topic starts the enabled workflows that read it, each with its own fields."""
    for trigger in conn.execute("""SELECT t.workflow_id, t.node_id, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                                   WHERE t.type = 'kafka' AND t.value = %s""", (content["topic"],)).fetchall():
        message = understood(content["body"], Graph.model_validate(trigger["graph"]).node(trigger["node_id"]).params)
        start_run(conn, trigger["workflow_id"], trigger["graph"], trigger["node_id"], output=message["text"], context=variables([message]))


def on_message(conn, content: dict) -> None:
    """An application announced something: the fields its signal declares are read in what it sent."""
    message = understood(content["body"], config.SIGNALS[content["name"]].fields)
    on_signal(conn, {"name": content["name"], "signal": {**message, "id": str(message.get("id") or content["event"])}})


def on_signal(conn, content: dict) -> None:
    """Starts the enabled workflows that wait for it. Received again, it starts nothing."""
    name, signal, started = content["name"], content["signal"], 0
    if not conn.execute("""INSERT INTO signals (name, id, content) VALUES (%s, %s, %s)
                           ON CONFLICT DO NOTHING RETURNING id""", (name, signal["id"], Jsonb(signal))).fetchone():
        return
    is_alert = name == ALERT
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


def on_ended(conn, content: dict) -> None:
    """A run is over: it starts the workflows that wait for that; never its own, nor what led to it. A failure is said once, until it works again."""
    run = conn.execute("SELECT ancestors FROM runs WHERE id = %s", (content["id"],)).fetchone()
    if not run or not conn.execute("SELECT 1 FROM workflows WHERE id = %s AND enabled AND deleted_at IS NULL", (content["workflow_id"],)).fetchone():
        return
    failed, ancestors = content["status"] == "failed", [*run["ancestors"], content["workflow_id"]]
    outputs = [FINISHED] + [SUCCEEDED] * (not failed) + [FAILED if failed else RECOVERED] * failures.changed(conn, content["workflow_id"], content["status"])
    found = conn.execute("""SELECT t.workflow_id, t.node_id, t.value, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                            WHERE t.type = 'failure' AND t.value = ANY(%s) AND t.workflow_id <> ALL(%s::bigint[])""", (outputs, ancestors)).fetchall()
    # What a called workflow already said is not said again by the one that calls it, to those that watch them all.
    about = content["id"] if failed else (conn.execute("""SELECT id::text FROM runs WHERE workflow_id = %s AND status = 'failed' ORDER BY created_at DESC LIMIT 1""", (content["workflow_id"],)).fetchone() or {}).get("id")
    said_already = bool(found) and about is not None and failures.by_a_call(conn, about)
    for trigger in found:
        if said_already and Graph.model_validate(trigger["graph"]).node(trigger["node_id"]).value == ANY:
            continue
        if Graph.model_validate(trigger["graph"]).node(trigger["node_id"]).value in (ANY, str(content["workflow_id"])):
            message = failures.message(conn, content["id"], trigger["value"])
            start_run(conn, trigger["workflow_id"], trigger["graph"], trigger["node_id"], signal=trigger["value"], output=message["text"], context=variables([message]), ancestors=ancestors)


DEAL = {"ended": on_ended, "call": on_call, "returned": on_returned, "run": on_run, "retry": on_retry, "launch": on_launch, "answer": on_answer, "later": on_later, "finished": on_finished, "topic": on_topic, "message": on_message, "signal": on_signal}


def deal() -> bool:
    """The next thing in the inbox. False when there is none."""
    with db.pool.connection() as conn:
        if not (found := queues.oldest(conn)):
            return False
        try:
            if not queues.begin(found):
                raise RuntimeError("engines stopped while dealing with it")
            with conn.transaction():
                DEAL[found["kind"]](conn, found["content"])
        except (OperationalError, InterfaceError):  # the database: it will be done again
            raise
        except Exception:
            log.exception("%s given up (%s)", found["kind"], found["lane"])
            if (found["lane"] or "").startswith("run:"):
                given_up = conn.execute("UPDATE runs SET status = 'failed', finished_at = now() WHERE id = %s AND status = 'running' RETURNING id::text, workflow_id",
                                        (found["lane"].removeprefix("run:"),)).fetchone()
                if given_up:
                    ended(conn, given_up["id"], given_up["workflow_id"], "failed")
        queues.dealt(conn, found)
    return True


class Engine(Service):
    """Any number can work together. A few threads each: a very long loop does not hold everything."""
    role = "engine"

    def __init__(self, threads: int = 4) -> None:
        super().__init__(queues.INBOX)
        for _ in range(threads):
            self.repeat(deal, rings=True)
        self.repeat(fire_held, rings=True)  # a "collect" may have been released
        for task, seconds in ((fire_due, 5), (expire, 60), (forget, 3600), (self.look_outside, 5), (self.give_back, 5)):
            self.repeat(task, seconds)

    def look_outside(self) -> None:
        with db.pool.connection() as conn:
            calendars.ask(conn)
            watches.ask(conn)

    def give_back(self) -> None:
        """When the database comes back, the workers need a moment to say they are alive."""
        if self.steady():
            queues.give_back()
