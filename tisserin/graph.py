"""What a workflow is: its shape, its checks, and the text that goes from node to node. Nothing here knows the editor:
the position of the nodes is kept apart (column layout) and changes nothing to a run."""
import json
import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

from cronsim import CronSim, CronSimError
from pydantic import BaseModel, Field

from . import config
from .config import SLUG, VARIABLE, ZONE
from .i18n import said, t

TIMES, ACTIONABLE = ("cron", "date"), ("agent", "action")
READ = ("http", "logs", "metric")  # read elsewhere, when the run needs it
DATA = ("prompt", "json", *READ)
GATES = ("filter", "group")  # let the data through, or hold it, without changing it
FIRING, RESOLVED, FOLDER = "firing", "resolved", "folder:"
START, END, CATEGORY = "start", "end", "category:"
OUTPUTS = {"alert": (FIRING, RESOLVED), "event": (START, END)}  # the others have a single one, without a name
# A cable starts the node it reaches, except on "aggregate", which only brings data.
INPUTS = {**{kind: () for kind in (*TIMES, "event", "signal", "alert", "kafka")}, **{kind: ("",) for kind in (*DATA, *ACTIONABLE, *GATES)}, "union": ("trigger", "aggregate")}
# A node starts again for every cable that reaches it: without a limit, chained diamonds would explode.
MAX_STEPS = 200


class Node(BaseModel):
    """A node does one thing and is set with one value; anything richer is assembled."""
    id: str = Field(pattern=r"^[A-Za-z0-9-]{1,40}$")
    type: Literal["signal", "alert", "kafka", "cron", "date", "event", "agent", "action", "prompt", "json", "http", "logs", "metric", "union", "filter", "group"]
    # signal, agent, action: its name; alert: a Grafana rule, or "folder:<title>"; kafka: the topic; cron: the expression; date: YYYY-MM-DDTHH:MM;
    # event: <calendar>/<uid>, <calendar>/category:<name>, or a whole <calendar>;
    # prompt, json: the text; http: the address; logs: LogQL; metric: PromQL; filter: the expected value; group: minutes.
    value: str = Field("", max_length=100_000)
    # filter: "field"; logs: "minutes"; event: "before", in minutes; kafka: {field: path in the message}; action: its settings. {{name}} is a field of what started the run.
    params: dict[str, str] = Field(default_factory=dict, max_length=20)
    # union only: wait for the aggregates still running in the same run.
    wait: bool = True
    # Any node: it does nothing and lets through what it gets. A start gets nothing, so it starts nothing.
    off: bool = False

    @property
    def calendar(self) -> str:
        return self.value.partition("/")[0]

    def before(self) -> int:
        """How long before an event it starts."""
        value = int(self.params.get("before", "").strip() or 0)
        if not 0 <= value <= 43_200:
            raise ValueError("30 days at most")
        return value

    def minutes(self) -> int:
        """The delay of a group, or the period of logs. ValueError when it does not fit."""
        value = int((self.value if self.type == "group" else self.params.get("minutes", "") or "60").strip())
        if not 1 <= value <= 10_080:
            raise ValueError("between 1 minute and 7 days")
        return value

    def awaits(self, signal: dict) -> bool:
        return self.value in (signal["rule"], FOLDER + signal["folder"])

    def lets(self, context: dict[str, str], data: str) -> bool:
        """A filter, whatever the case. "text": the data contains the value; another field: it is the value, or one of its
        items when it is a list."""
        name, wanted = self.params.get("field", ""), self.value.strip().lower()
        if name == "text":
            return wanted in data.lower()
        found = context.get(name, "").lower()
        return name in context and wanted in {found, *(part.strip() for part in re.split(r"[,|]", found))}


def variables(signals: list[dict]) -> dict[str, str]:
    """What {{name}} is worth in a run: the fields of the signal, and the labels of an alert. For grouped signals, different
    values are joined with "|", which reads as a choice after =~."""
    found: dict[str, dict[str, None]] = {}
    for signal in signals:
        if labels := signal.get("labels"):
            found.setdefault("labels", {})[", ".join(f"{k}={v}" for k, v in sorted(labels.items()))] = None
        for name, value in {**signal.get("labels", {}), **{k: v for k, v in signal.items() if k not in ("id", "text", "labels")}}.items():
            text = ", ".join(map(str, value)) if isinstance(value, list) else value if isinstance(value, str) else json.dumps(value)
            found.setdefault(name, {})[text] = None
    return {name: "|".join(texts) for name, texts in found.items()}


def fill(text: str, known: dict[str, str], quoted: bool = False) -> str:
    """Replaces the {{names}}. quoted: for a query, where the value is between quotes. ValueError when one is missing."""
    def value(match: re.Match) -> str:
        if match[1] not in known:
            if match[2] is not None:
                return match[2]
            raise ValueError(t("{name} is not in what started this workflow", name=match[0]))
        return json.dumps(known[match[1]], ensure_ascii=False)[1:-1] if quoted else known[match[1]]
    return VARIABLE.sub(value, text)


class Edge(BaseModel):
    source: str
    target: str
    output: str = ""  # "firing" or "resolved", for an alert; "start" or "end", for an event
    input: str = ""  # "trigger" or "aggregate", for a union

    @property
    def fires(self) -> bool:
        return self.input != "aggregate"


class Graph(BaseModel):
    nodes: list[Node] = Field(default_factory=list, max_length=200)
    edges: list[Edge] = Field(default_factory=list, max_length=1000)

    def stored(self) -> dict:
        """What goes to the database: only what differs from its default."""
        return {"nodes": [n.model_dump(exclude_defaults=True) for n in self.nodes],
                "edges": [e.model_dump(exclude_defaults=True) for e in self.edges]}

    def node(self, node_id: str) -> Node:
        return next(n for n in self.nodes if n.id == node_id)

    def inputs(self, node_id: str) -> list[Edge]:
        return [e for e in self.edges if e.target == node_id]

    def static(self, node: Node) -> bool:
        """Data nothing starts: available at any time, but it starts nothing."""
        return node.type in DATA and not self.inputs(node.id)

    def fired(self, node_id: str, output: str = "") -> list[str]:
        return [e.target for e in self.edges if e.source == node_id and e.output == output and e.fires]

    def holds(self, node_id: str) -> bool:
        """A group that is on ends a run, and starts another."""
        node = self.node(node_id)
        return node.type == "group" and not node.off

    def reachable(self, start: str, output: str = "") -> set[str]:
        """The start and everything it leads to. A group ends a run, and starts another."""
        seen, todo = {start}, self.fired(start, output)
        while todo:
            current = todo.pop()
            if current not in seen:
                seen.add(current)
                todo += [] if self.holds(current) else self.fired(current)
        return seen

    def activations(self, start: str, output: str = "") -> int:
        """How many steps a start can produce. The graph must not loop."""
        known: dict[str, int] = {}

        def count(node_id: str) -> int:
            if node_id not in known:
                known[node_id] = 1 + (0 if self.holds(node_id) else sum(map(count, self.fired(node_id))))
            return known[node_id]
        return 1 + sum(map(count, self.fired(start, output)))

    def sources(self) -> list[tuple[Node, str]]:
        """What starts a run, with the output concerned: signals, times, groups, and agents nothing comes before. Off or not."""
        found = []
        for node in self.nodes:
            if node.type in OUTPUTS:
                found += [(node, name) for name in sorted({e.output for e in self.edges if e.source == node.id})]
            elif node.type in ("signal", "kafka", "group", *TIMES) or node.type == "agent" and not self.inputs(node.id):
                found.append((node, ""))
        return found


ORDER = {"prompt": 0, "union": 1, "json": 2, "http": 2, "signal": 3, "alert": 3, "kafka": 3, "event": 3, "group": 3, "logs": 4, "metric": 4, "agent": 4, "action": 4, "cron": 5, "date": 5}
TITLES = {"json": "JSON", "http": "Answer of {name}", "signal": "Signal {name}", "alert": "Grafana alert", "kafka": "Message of {name}", "event": "Event", "logs": "Logs {name}",
          "metric": "Metric {name}", "action": "Result of {name}", "agent": "Output of {name}", "cron": "Date and time", "date": "Date and time"}


def merge(parts: list[tuple[Node, str]]) -> str:
    """The text of a union. A single text goes through as it is; otherwise the prompts come first, then the rest, each with
    a title, in the order of the cables."""
    parts = sorted((p for p in parts if p[1].strip()), key=lambda p: ORDER[p[0].type])
    if len(parts) == 1:
        return parts[0][1]
    return "\n\n".join(f"{said(TITLES[n.type], name=n.value)}:\n\n{text}" if n.type in TITLES else text for n, text in parts)


def timestamp() -> str:
    return datetime.now(ZONE).isoformat(timespec="minutes")


def next_time(kind: str, value: str, after: datetime | None = None) -> datetime | None:
    """The next time, in the configured time zone; None when it is past. ValueError when the value is wrong."""
    after = after or datetime.now(timezone.utc)
    if kind == "date":
        at = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=ZONE)
        return at if at > after else None
    if len(value.split()) != 5:
        raise ValueError("five fields expected")
    try:
        return next(CronSim(value, after.astimezone(ZONE)))
    except (CronSimError, StopIteration) as error:
        raise ValueError(str(error)) from error


def structure_errors(graph: Graph) -> list[str]:
    """Refused even for a draft: the editor makes nothing of the kind."""
    nodes = {n.id: n for n in graph.nodes}
    if len(nodes) != len(graph.nodes):
        return [t("Two nodes have the same id.")]
    if len({(e.source, e.output, e.target, e.input) for e in graph.edges}) != len(graph.edges):
        return [t("The same cable exists twice.")]
    for edge in graph.edges:
        if edge.source not in nodes or edge.target not in nodes:
            return [t("A cable leads to a missing node.")]
        source, target = nodes[edge.source], nodes[edge.target]
        if edge.input not in INPUTS[target.type] or edge.output not in OUTPUTS.get(source.type, ("",)):
            return [t("A cable cannot go from {source} to {target}.", source=source.type, target=target.type)]
    # Aggregates count too: a union cannot wait for what it starts.
    left = set(nodes)
    while ready := {n for n in left if not any(e.source in left for e in graph.edges if e.target == n)}:
        left -= ready
    return [t("The workflow loops.")] if left else []


def value_error(node: Node) -> str | None:
    """What is wrong with the value of a node, times aside."""
    value = node.value.strip()
    if node.type == "signal" and node.value not in config.SIGNALS:
        return t("Choose a signal.")
    if node.type == "alert" and not value.removeprefix(FOLDER):
        return t("Choose an alert.")
    if node.type == "kafka":
        if not config.KAFKA or not re.fullmatch(r"[A-Za-z0-9._-]+", node.value):
            return t("Choose a topic.")
        for name, path in node.params.items():
            if not re.fullmatch(r"\w+", name) or name in config.RESERVED | {"id"}:
                return t("{name} cannot be the name of a field.", name=name)
            if not path.strip():
                return t("{name}: missing path.", name=name)
    if node.type == "event":
        if node.calendar not in config.CALENDARS:
            return t("Choose an event.")
        try:
            node.before()
        except ValueError:
            return t("Invalid duration.")
    if node.type == "agent" and not (SLUG.fullmatch(node.value) and node.value in config.AGENTS):
        return t("Choose an agent.")
    if node.type == "action" and node.value not in config.ACTIONS:
        return t("Choose an action.")
    allowed = config.settings(node.value) if node.type == "action" else node.params if node.type == "kafka" else {"filter": ["field"], "logs": ["minutes"], "event": ["before"]}.get(node.type, [])
    if unknown := set(node.params) - set(allowed):
        return t("Unknown setting: {names}", names=", ".join(sorted(unknown)))
    if node.type == "filter" and not (node.params.get("field") and value):
        return t("Incomplete filter.")
    if node.type in ("group", "logs"):
        try:
            node.minutes()
        except ValueError:
            return t("Invalid duration.")
    if node.type in ("logs", "metric") and not value:
        return t("Empty query.")
    if node.type == "prompt" and not value:
        return t("Empty prompt.")
    if node.type == "json":
        try:
            json.loads(value)
        except ValueError:
            return t("Invalid JSON.")
    if node.type == "http":
        try:
            url = urlsplit(value)
            valid = url.scheme in ("http", "https") and url.hostname and not re.search(r"\s", value)
        except ValueError:
            valid = False
        if not valid:
            return t("Invalid address.")
    return None


def activation_errors(graph: Graph, known: set[tuple[str, str]] = frozenset()) -> list[dict]:
    """What keeps a workflow from running, node by node. A node that is off is checked as if it were on, its settings aside. known: dates (node, value) accepted earlier, which may be past now."""
    errors = []

    def add(node: Node | None, text: str) -> None:
        errors.append({"node": node and node.id, "text": text})

    sources = graph.sources()
    paths = [graph.reachable(node.id, output) for node, output in sources]
    reached = set().union(*(path for (node, _), path in zip(sources, paths) if node.type != "group"))
    for _ in graph.nodes:  # a group starts nothing when nothing reaches it
        reached = reached.union(*(path for (node, _), path in zip(sources, paths) if node.type == "group" and node.id in reached))
    for node in graph.nodes:
        inputs, outgoing = graph.inputs(node.id), [e for e in graph.edges if e.source == node.id]
        if node.off:
            pass
        elif error := value_error(node):
            add(node, error)
        elif node.type in TIMES:
            try:
                if next_time(node.type, node.value) is None and (node.id, node.value) not in known:
                    add(node, t("Past date."))
            except ValueError:
                add(node, t("Invalid cron.") if node.type == "cron" else t("Choose a date."))
        if not outgoing and (node.type not in ACTIONABLE or node.type == "agent" and not inputs):
            add(node, t("Output not connected."))
        if graph.static(node):
            if any(e.fires for e in outgoing):
                add(node, t("Nothing starts it."))
        elif node.type == "union" and not any(e.fires for e in inputs):
            add(node, t("Missing trigger."))
        elif node.type in ("action", *GATES) and not inputs:
            add(node, t("Input not connected."))
        elif inputs and node.id not in reached and any(not graph.static(graph.node(e.source)) for e in inputs if e.fires):
            add(node, t("Nothing starts it."))
        if node.type == "union":
            aggregates = [e for e in inputs if not e.fires]
            if not aggregates:
                add(node, t("Missing data."))
            for edge in aggregates:
                source = graph.node(edge.source)
                if not graph.static(source) and any(e.fires for e in inputs) and not any(
                        node.id in path and source.id in path and (start.id != source.id or output == edge.output)
                        for (start, output), path in zip(sources, paths)):
                    add(node, t("Trigger and data never come from the same start."))
                    break
    for source, output in sources:
        if graph.activations(source.id, output) > MAX_STEPS:
            add(source, t("Over {count} steps.", count=MAX_STEPS))
    if not any(n.type in ACTIONABLE and graph.inputs(n.id) for n in graph.nodes):
        add(None, t("This workflow starts no agent and no action."))
    return errors
