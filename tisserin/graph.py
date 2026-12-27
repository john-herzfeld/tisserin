"""What a workflow is: its shape, its checks, and the text that goes from node to node. Nothing here knows the editor:
the position of the nodes is kept apart (column layout) and changes nothing to a run."""
import json
import operator
import re
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, DecimalException, localcontext
from typing import Literal

from cronsim import CronSim, CronSimError
from pydantic import BaseModel, Field, model_validator

from . import config, mail
from .config import SLUG, VARIABLE
from .i18n import t
from .texts import MAX_BYTES, holes, is_json, placeholders

TIMES, ACTIONABLE = ("cron", "date"), ("agent", "action")
ENDS = (*ACTIONABLE, "http", "dbwrite", "preview", "call", "out")  # what a workflow may lead to
READ = ("logs", "metric", "dbread")  # read elsewhere, when the run needs it
FIELDS = ("action", "dbread", "dbwrite", "call")  # a cable can bring each of their fields, on a socket "set.…"
ASSEMBLED = ("tojson", "http")  # made once, when all its cables have come: any of them can start it, and data nothing starts can come by the same sockets
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
CALLBACK = "callback"  # the "wait" of an "http": the answer comes later, on /api/finished
DATA = ("prompt", "text", "integer", "json", "schema", *READ)
DRAFTS = ("trigger", "source", "actionable")  # just added in the editor: become another type once chosen
CONDITIONS = ("is", "is-not", "contains", "contains-not", "greater", "less", "empty", "empty-not", "number", "digits", "letters", "alphanumeric", "ascii", "json")
ALONE = ("empty", "empty-not", "number", "digits", "letters", "alphanumeric", "ascii", "json")  # these compare with nothing
ITEMS = "items"
ON_TRIGGER, NOW, MAX_HELD = "trigger", "now", 1000  # a "collect" that waits for a cable on its input "now"
MATH = {"add": operator.add, "subtract": operator.sub, "multiply": operator.mul, "divide": operator.truediv, "min": min, "max": max, "round": None}
FIRING, RESOLVED, FOLDER = "firing", "resolved", "folder:"
ANY, FINISHED, SUCCEEDED, FAILED, RECOVERED = "any", "finished", "succeeded", "failed", "recovered"  # a "failure", shown as Workflow: which one, and its outputs
START, END, CATEGORY = "start", "end", "category:"
# The nodes that work on a text: what "value" can be, and their sockets besides the text itself.
TEXT = {"split": (("first", "last", "number", "all"), ("separator", "number")), "strip": (("both", "start", "end"), ("characters",)), "replace": (("",), ("find", "with")),
        "contains": (("", "case"), ("find",)), "length": (("characters", "words", "lines"), ()), "count": (("", "case"), ("find",))}
DRAWN = ("note", "linked", "input", "output")  # for the editor: none of them is left in what the engine runs, see assembled()
DOORS = ("input", "output")  # of a group: what its cables go through
GATHER = ("union", "collect", "if", "math", "bool", "keyvalue", *ASSEMBLED, *TEXT)  # these wait for all their cables
OUTPUTS = {"alert": (FIRING, RESOLVED), "event": (START, END), "failure": (FINISHED, SUCCEEDED, FAILED, RECOVERED)}  # the others have a single one, without a name
FAILURE_FIELDS = ("workflow", "status", "step", "error", "url", "run")
RETRY = "tisserin.retry"  # the action that does again what failed in the run that started this one
EVENT_FIELDS = ("title", "category", "place", "start", "end", "calendar", "guests", "url", "description")
CALL_OUT = "out."  # the outputs of a "call": one for each "out" of the workflow, and "failed"
SET = "set."  # the socket of a field of an action: "set.subject"
HOLE = "name."  # the socket of a {{name}} of an "http": "name.agent"
BRANCHES = ("true", "false")  # the outputs of an "if": one of them in each run
# A cable starts the node it reaches, except on "aggregate", "key", "value", "find"…, which only bring data.
INPUTS = {**{kind: () for kind in (*TIMES, "button", "event", "failure", "signal", "alert", "kafka", "dbrows", "note", "linked", "input", "in")}, **{kind: ("",) for kind in (*DATA, *ACTIONABLE, "foreach", "collect", "preview", "source", "actionable", "output", "call", "out")}, "trigger": (), "union": ("trigger", "aggregate"), "bool": ("", "value")}
ONLY_DATA = re.compile(r"aggregate|value|key\d*|separator|number|characters|find|with|set\..+")
SINGLE = re.compile(r"(key|value)\d*|separator|number|characters|find|with|url|body|read|set\..+|name\..+")  # sockets that take one cable
# A node starts again for every cable that reaches it: without a limit, chained diamonds would explode.


class Node(BaseModel):
    """A node does one thing and is set with one value; anything richer is assembled."""
    id: str = Field(pattern=r"^[A-Za-z0-9-]{1,40}$")
    type: Literal["signal", "alert", "kafka", "dbrows", "dbread", "dbwrite", "cron", "date", "button", "event", "failure", "agent", "action", "http", "prompt", "text", "integer", "json", "schema", "logs", "metric", "union", "foreach", "collect", "if", "math", "bool", "keyvalue", "tojson", "preview",
                  "split", "strip", "replace", "contains", "length", "count", "trigger", "source", "actionable", "in", "out", "call", *DRAWN]
    # signal, agent, action: its name; alert: a Grafana rule, or "folder:<title>"; kafka: the topic; cron: the expression; date: YYYY-MM-DDTHH:MM;
    # failure: the number of a workflow, or "any";
    # event: <calendar>/<uid>, <calendar>/category:<name>, or a whole <calendar>;
    # prompt, text, json: the text; integer: the number; button: nothing; schema: a JSON Schema; logs: LogQL; metric: PromQL; foreach: how many items at most, empty for no limit; collect: "items", "trigger", or minutes; if: one of CONDITIONS; math: one of MATH;
    # keyvalue: "get", "set" or "remove"; tojson: the numbers of its pairs, "1,2"; split, strip…: see TEXT, "case" being case sensitive.
    # dbrows, dbread, dbwrite: a database; http: one of METHODS.
    # in, out: the name of an entrance or an exit of a workflow that others call; call: the number of the workflow.
    # note: its text; linked: the number of a group; input, output: the name of a socket of the group they are in.
    value: str = Field("", max_length=100_000)
    # if: "field" of the start to test instead of the data, and "value"; math: "value"; logs: "minutes", and "count", "source" for how many lines each source wrote instead of the lines; event: "before", in minutes; kafka: {field: path in the message};
    # keyvalue: "key", "value"; tojson: "key1", "value1"…, when no cable brings them; split, strip…: see TEXT; collect: "format", json or text; schema, prompt: "schema", "prompt", the name of the shared one it follows; action: its settings;
    # dbread, dbwrite: "sql", and what its :names are worth; dbrows: "table", "column", which goes up, and "minutes" between two looks. {{name}} is a field of what started the run.
    # http: "url", "header1" and its "value1"…, "body", "read", the part of the answer to keep, "wait", and "name.agent" for what {{agent}} is worth in them.
    params: dict[str, str] = Field(default_factory=dict, max_length=40)
    # union only: wait for the aggregates still running in the same run.
    wait: bool = True
    # Any node: it does nothing and lets through what it gets. A start gets nothing, so it starts nothing.
    off: bool = False

    @property
    def pairs(self) -> list[str]:
        return [n for n in self.value.split(",") if n] if self.type == "tojson" else []

    @property
    def collects_items(self) -> bool:
        return self.type == "collect" and self.value == ITEMS and not self.off

    @property
    def form(self) -> dict[str, config.Setting]:
        """The fields of an action that describes its own."""
        return self.type == "action" and self.value in config.ACTIONS and config.ACTIONS[self.value].form or {}

    @property
    def fields(self) -> dict[str, str | None]:
        """Those of an action, with their default, or of a query."""
        if self.type in ("dbread", "dbwrite"):
            return dict.fromkeys(self.names)
        return config.settings(self.value) if self.type == "action" and self.value in config.ACTIONS else {}

    @property
    def names(self) -> list[str]:
        """The :names of a query."""
        return placeholders(self.params.get("sql", ""))

    @property
    def inputs(self) -> tuple[str, ...]:
        """The sockets a cable can reach."""
        if self.type == "tojson":
            return tuple(name + n for n in self.pairs for name in ("key", "value"))
        if self.type == "if":
            return ("",) if self.value in ALONE else ("", "value")
        if self.type == "collect":
            return ("", NOW) if self.value == ON_TRIGGER else ("",)
        if self.type == "math":
            return ("", "value")
        if self.type == "keyvalue":
            return ("", "key", "value") if self.value == "set" else ("", "key")
        if self.type == "action":
            return ("", *(SET + name for name in (self.fields if not self.form else [name for name, setting in self.form.items() if setting.type in config.TYPES])))
        if self.type in ("dbread", "dbwrite"):
            return ("", *(SET + name for name in self.names))
        if self.type in TEXT:
            return ("", *(name for name in TEXT[self.type][1] if name != "number" or self.value == "number"))
        if self.type == "http":
            return ("", "url", *(f"value{n}" for n in self.headers), *(() if self.value == "GET" else ("body",)), *(HOLE + name for name in self.holes()), "read")
        return INPUTS[self.type]

    @property
    def headers(self) -> list[str]:
        """The numbers of the headers of a request."""
        return sorted((name[6:] for name in self.params if re.fullmatch(r"header\d{1,4}", name)), key=int) if self.type == "http" else []

    def holes(self, brought: set[str] | dict[str, str] = frozenset()) -> dict[str, str | None]:
        """The {{names}} of a request, with their default; not those of a text a cable replaces. Tisserin knows {{id}}."""
        written = ("url", *(f"value{n}" for n in self.headers), *(() if self.value == "GET" else ("body",))) if self.type == "http" else ()
        found: dict[str, str | None] = {}
        for name in written:
            for hole, default in ({} if name in brought else holes(self.params.get(name, ""))).items():
                if hole != "id" and found.get(hole) is None:
                    found[hole] = default
        return found

    @property
    def outputs(self) -> tuple[str, ...]:
        if self.type == "failure" and self.value == ANY:
            return FAILED, RECOVERED  # every run of every workflow would be too much
        if self.type == "call":
            return (FAILED,)  # and one for each exit of the workflow: see calls.py
        return () if self.type in ("note", "linked", "output", "out") else BRANCHES if self.type == "if" else OUTPUTS.get(self.type, ("",))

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
        """The delay of a "collect", the period of logs, or between two looks at a table. ValueError when it does not fit."""
        value = int((self.value if self.type == "collect" else self.params.get("minutes", "") or ("5" if self.type == "dbrows" else "60")).strip())
        if not 1 <= value <= 10_080:
            raise ValueError("between 1 minute and 7 days")
        return value

    def awaits(self, signal: dict) -> bool:
        return self.value in (signal["rule"], FOLDER + signal["folder"])


class Edge(BaseModel):
    source: str
    target: str
    output: str = ""  # "firing" or "resolved", for an alert; "start" or "end", for an event; "finished", "succeeded", "failed" or "recovered", for a failure; "true" or "false", for an if
    input: str = ""  # "trigger" or "aggregate", for a union; "key", "value1"…: see Node.inputs

    @property
    def fires(self) -> bool:
        return not ONLY_DATA.fullmatch(self.input)


class Graph(BaseModel):
    nodes: list[Node] = Field(default_factory=list, max_length=200)
    edges: list[Edge] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="before")
    @classmethod
    def up_to_date(cls, given: object) -> object:
        """Workflows saved or exported with nodes that changed since. A filter is an "if" whose false output leads nowhere;
        a group is a "collect" that waits for some time."""
        nodes = given.get("nodes") if isinstance(given, dict) else None
        types = {n.get("id"): n.get("type") for n in nodes if isinstance(n, dict)} if isinstance(nodes, list) else {}
        if not {"filter", "group"} & set(types.values()):
            return given

        def changed(node: object) -> object:
            kind = node.get("type") if isinstance(node, dict) else None
            if kind == "group":
                return {**node, "type": "collect"}
            if kind != "filter":
                return node
            field = (node.get("params") or {}).get("field", "")
            return {**node, "type": "if", "value": "contains" if field == "text" else "is",
                    "params": {**({} if field in ("", "text") else {"field": field}), "value": node.get("value", "")}}
        return {**given, "nodes": [changed(n) for n in nodes],
                "edges": [{**e, "output": "true"} if isinstance(e, dict) and types.get(e.get("source")) == "filter" else e for e in given.get("edges") or []]}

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
        return node.type in DATA and not self.inputs(node.id) or node.type == "in" and node.id != self.entry()

    def entry(self) -> str | None:
        """The "in" that starts the workflow: the first whose cable starts something. The others only bring data."""
        entrances = [n.id for n in self.nodes if n.type == "in"]
        firing = [e for e in self.edges if e.fires and e.source in entrances] if len(entrances) > 1 else []
        starting = {e.source for e in firing if self.node(e.target).type not in ASSEMBLED} or {e.source for e in firing}
        return next((i for i in entrances if i in starting), entrances[0] if entrances else None)

    def gathers(self, node: Node) -> bool:
        """Does it wait for all its cables? An action or a query does when one brings a field."""
        return node.type in GATHER or node.type in FIELDS and any(not e.fires for e in self.inputs(node.id))

    def fired(self, node_id: str, output: str | None = None) -> list[str]:
        """What a node starts, by one of its outputs or by all."""
        return [e.target for e in self.leaving(node_id, output)]

    def leaving(self, node_id: str, output: str | None = None) -> list[Edge]:
        """The cables that start something; those that make a "collect" leave come last."""
        return sorted((e for e in self.edges if e.source == node_id and output in (None, e.output) and e.fires), key=lambda e: e.input == NOW)

    def holds(self, node_id: str) -> bool:
        """A "collect" that waits for some time, or for a trigger, ends a run and starts another."""
        node = self.node(node_id)
        return node.type == "collect" and node.value != ITEMS and not node.off

    def reachable(self, start: str, output: str | None = None) -> set[str]:
        """The start and everything it leads to, up to the "collect" nodes that start another run."""
        seen, todo = {start}, self.fired(start, output)
        while todo:
            current = todo.pop()
            if current not in seen:
                seen.add(current)
                todo += [] if self.holds(current) else self.fired(current)
        return seen

    def sources(self) -> list[tuple[Node, str]]:
        """What starts a run, with the output concerned: signals, times, delays, and agents nothing comes before. Off or not."""
        found = []
        for node in self.nodes:
            if node.type in OUTPUTS:
                found += [(node, name) for name in sorted({e.output for e in self.edges if e.source == node.id})]
            elif node.type in ("signal", "kafka", "dbrows", "button", *TIMES) or node.type == "in" and node.id == self.entry() or node.type == "collect" and node.value != ITEMS or node.type == "agent" and not self.inputs(node.id):
                found.append((node, ""))
        return found


ORDER = {"prompt": 0, "text": 2, "integer": 2, "button": 5, "union": 1, "json": 2, "schema": 2, "signal": 3, "alert": 3, "kafka": 3, "dbrows": 3, "event": 3, "failure": 3, "in": 3, "call": 4, "out": 2, "collect": 3, "foreach": 2, "keyvalue": 2, "tojson": 2, "math": 2, "bool": 2, "if": 2, "preview": 2, "logs": 4, "metric": 4, "dbread": 4, "dbwrite": 4, "agent": 4, "action": 4, "http": 4, "cron": 5, "date": 5, **dict.fromkeys(TEXT, 2)}


def merge(parts: list[tuple[Node, str]]) -> str:
    """The text of a union: what arrived, one after the other, and nothing else. The prompts come first, then the rest in the
    order of the cables."""
    return "\n".join(text for _, text in sorted((p for p in parts if p[1].strip()), key=lambda p: ORDER[p[0].type]))


def items(text: str, limit: int | None = None) -> list[str]:
    """The items of a JSON list, as texts. ValueError when it is not one, or is too long."""
    try:
        found = parsed(text)
    except ValueError:
        found = None
    if not isinstance(found, list):
        raise ValueError(t("This data is not a JSON list."))
    if limit and len(found) > limit:
        raise ValueError(t("{count} items: {limit} at most.", count=len(found), limit=limit))
    return [item if isinstance(item, str) else json.dumps(item, ensure_ascii=False) for item in found]


def together(texts: list[str], node: Node) -> str:
    """What a "collect" gives: a JSON list, or the texts, one after the other."""
    if node.params.get("format", "json" if node.value == ITEMS else "text") == "json":
        return "[" + ", ".join(map(as_value, texts)) + "]"
    return "\n".join(texts)


def parsed(text: str) -> object:
    """JSON. ValueError when it is not."""
    def refuse(name: str) -> None:
        raise ValueError(name)  # NaN and Infinity: read by Python, but not JSON
    try:
        return json.loads(text, parse_constant=refuse)
    except RecursionError as error:
        raise ValueError("too deep") from error


def as_value(text: str) -> str:
    """A text as a value in JSON: a number, a list… as it is written, anything else as a string."""
    try:
        parsed(text)
        return text.strip()
    except ValueError:
        return json.dumps(text, ensure_ascii=False)


def number(text: str) -> Decimal:
    try:
        found = Decimal(text.strip())
        if found.is_finite() and (not found or abs(found.adjusted()) <= 30):
            return found
    except DecimalException:
        pass
    raise ValueError(t("“{value}” is not a number.", value=text.strip()[:50]))


def holds_something(text: str | None) -> bool:
    """Is there any data? None: nothing came. An empty JSON is nothing; "false" and "0" are something."""
    if text is None or not text.strip():
        return False
    try:
        return parsed(text) not in (None, [], {})
    except ValueError:
        return True


def meets(condition: str, found: str, wanted: str, items: bool = False) -> bool:
    """A condition, whatever the case. items: a list is also each of its items. ValueError when a number is expected."""
    if condition.endswith("-not"):
        return not meets(condition.removesuffix("-not"), found, wanted, items)
    if condition in ("greater", "less"):
        return number(found) > number(wanted) if condition == "greater" else number(found) < number(wanted)
    found, wanted = found.strip(), wanted.strip().lower()
    if condition != "json":
        found = found.lower()
    if condition == "empty":
        return not found
    if condition in ("digits", "letters", "alphanumeric"):
        return {"digits": str.isdecimal, "letters": str.isalpha, "alphanumeric": str.isalnum}[condition](found)
    if condition == "ascii":
        return found != "" and found.isascii()
    if condition in ("number", "json"):
        try:
            return isinstance(parsed(found), (dict, list)) if condition == "json" else bool(number(found) or True)
        except ValueError:
            return False
    if condition == "contains":
        return wanted in found
    if wanted in {found, *(part.strip() for part in re.split(r"[,|]", found) if items)}:
        return True
    try:
        return number(found) == number(wanted)
    except ValueError:
        return False


def calculate(operation: str, a: str, b: str) -> str:
    """b: the other number; the decimals to keep, for "round"."""
    x, y = number(a), number(b if b.strip() or operation != "round" else "0")
    with localcontext(prec=15 if operation == "divide" else 60):
        if operation == "round":
            if y != int(y) or not 0 <= y <= 15:
                raise ValueError(t("Decimals: from 0 to 15."))
            found = x.quantize(Decimal(1).scaleb(-int(y)), ROUND_HALF_UP)
        elif operation == "divide" and not y:
            raise ValueError(t("Division by zero."))
        else:
            found = MATH[operation](x, y)
        return format((found or Decimal(0)).normalize(), "f")


def position(text: str) -> int:
    found = number(text)
    if found != int(found) or found < 1:
        raise ValueError(t("Pieces are numbered from 1."))
    return int(found)


def rework(kind: str, how: str, text: str, given: dict[str, str]) -> str | None:
    """What a node of TEXT gives. None when there is no such piece. ValueError when it cannot be done."""
    if kind == "length":
        return str(len(text) if how == "characters" else len(text.split()) if how == "words" else len(text.splitlines()))
    if kind == "strip":
        return {"both": text.strip, "start": text.lstrip, "end": text.rstrip}[how](given["characters"] or None)
    if not (wanted := given["separator" if kind == "split" else "find"]):
        raise ValueError(t("Missing separator.") if kind == "split" else t("Missing text to find."))
    if kind == "split":
        pieces = text.split(wanted)
        if how == "all":
            return json.dumps(pieces, ensure_ascii=False)
        at = {"first": 1, "last": len(pieces)}.get(how) or position(given["number"])
        return pieces[at - 1] if at <= len(pieces) else None
    if kind == "replace":
        if len(text) + text.count(wanted) * (len(given["with"]) - len(wanted)) > MAX_BYTES:
            raise ValueError(t("Text over 900 kB."))
        return text.replace(wanted, given["with"])
    if how != "case":
        text, wanted = text.lower(), wanted.lower()
    return str(text.count(wanted)) if kind == "count" else "true" if wanted in text else "false"


def pick(body: object, path: str) -> object:
    """The value at issue.user.login; "" when there is none. A list is entered by position, or item by item: labels.name."""
    for index, part in enumerate(path.split(".")):
        if isinstance(body, list):
            if part.isdigit():
                body = body[int(part)] if int(part) < len(body) else ""
                continue
            return [v for item in body if (v := pick(item, ".".join(path.split(".")[index:]))) != ""]
        body = body.get(part, "") if isinstance(body, dict) else ""
    return "" if body is None else body


def key_value(operation: str, text: str, key: str, value: str = "") -> str | None:
    """get, set or remove a key, or a path such as customer.name. None when there is nothing to get. ValueError when it cannot be done."""
    try:
        body = parsed(text)
    except ValueError as error:
        raise ValueError(t("This data is not JSON.")) from error
    whole = isinstance(body, dict) and key in body  # a key that holds a dot
    if operation == "get":
        found = body[key] if whole else pick(body, key)
        return None if found in (None, "", []) else found if isinstance(found, str) else json.dumps(found, ensure_ascii=False)
    *parents, last = [key] if whole else key.split(".")
    target = body
    for part in parents:
        if isinstance(target, dict):
            if not isinstance(target.get(part), (dict, list)):
                if operation == "remove":
                    return text
                target[part] = {}
            target = target[part]
        elif isinstance(target, list) and part.isdigit() and int(part) < len(target):
            target = target[int(part)]
        else:
            break
    else:
        at = int(last) if isinstance(target, list) and last.isdigit() and int(last) < len(target) else last if isinstance(target, dict) else None
        if at is not None:
            if operation == "set":
                target[at] = json.loads(as_value(value))
            elif isinstance(target, list) or at in target:
                del target[at]
            return json.dumps(body, ensure_ascii=False)
    if operation == "remove":
        return text
    raise ValueError(t("{key} cannot be set in this data.", key=key))


def timestamp() -> str:
    return datetime.now(config.ZONE).isoformat(timespec="minutes")


def next_time(kind: str, value: str, after: datetime | None = None) -> datetime | None:
    """The next time, in the configured time zone; None when it is past. ValueError when the value is wrong."""
    after = after or datetime.now(timezone.utc)
    if kind == "date":
        at = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=config.ZONE)
        return at if at > after else None
    if len(value.split()) != 5:
        raise ValueError("five fields expected")
    try:
        return next(CronSim(value, after.astimezone(config.ZONE)))
    except (CronSimError, StopIteration) as error:
        raise ValueError(str(error)) from error


def loops(nodes: set[str], edges: list[Edge]) -> bool:
    left = set(nodes)
    while ready := {n for n in left if not any(e.source in left for e in edges if e.target == n)}:
        left -= ready
    return bool(left)


INSIDE = "--"  # between the id of a linked group and that of a node it holds


def inside(linked: str, node_id: str) -> str:
    return f"{linked}{INSIDE}{node_id}"


def outer(node_id: str) -> str:
    """The node of the editor: the linked group, for what it holds."""
    return node_id.partition(INSIDE)[0]


def lost(drawing: Graph, linked: str, content: Graph) -> list[Edge]:
    """The cables of a linked group that has not, or no longer, their socket."""
    doors = {(n.type, n.id) for n in content.nodes if n.type in DOORS}
    return [e for e in drawing.edges if e.target == linked and ("input", e.input) not in doors or e.source == linked and ("output", e.output) not in doors]


def assembled(drawing: Graph, groups: dict[str, Graph]) -> Graph:
    """What the engine runs: without the notes, and with the nodes of a group in place of its link. ValueError when it cannot be."""
    if not any(n.type in DRAWN for n in drawing.nodes):
        return drawing
    ids, linked = {n.id for n in drawing.nodes}, {n.id: n for n in drawing.nodes if n.type == "linked"}
    notes = {n.id for n in drawing.nodes if n.type == "note"}
    if len(ids) != len(drawing.nodes):
        raise ValueError(t("Two nodes have the same id."))
    if any(e.source not in ids - notes or e.target not in ids - notes for e in drawing.edges):
        raise ValueError(t("A cable leads to a missing node."))
    if loops(ids, drawing.edges):
        raise ValueError(t("The workflow loops."))
    if any(n.type in DOORS for n in drawing.nodes):
        raise ValueError(t("Only a group has inputs and outputs."))
    nodes, doors, edges = [n for n in drawing.nodes if n.id not in notes and n.id not in linked], [], []
    for node in linked.values():
        if not (content := groups.get(node.value)):
            raise ValueError(t("This group no longer exists."))
        if lost(drawing, node.id, content):
            raise ValueError(t("A cable leads to a missing node."))
        for held in content.nodes:
            if held.type in DOORS:
                doors.append(inside(node.id, held.id))
            elif held.type != "note":
                nodes.append(held.model_copy(update={"id": inside(node.id, held.id), "off": held.off or node.off}))
        edges += [e.model_copy(update={"source": inside(node.id, e.source), "target": inside(node.id, e.target)}) for e in content.edges]
    for edge in drawing.edges:
        edges.append(edge.model_copy(update={**({"source": inside(edge.source, edge.output), "output": ""} if edge.source in linked else {}),
                                             **({"target": inside(edge.target, edge.input), "input": ""} if edge.target in linked else {})}))
    for door in doors:  # what comes to it goes to where it leads
        into = [e for e in edges if e.target == door]
        edges = [new for e in edges if e.target != door for new in ([Edge(source=i.source, output=i.output, target=e.target, input=e.input) for i in into] if e.source == door else [e])]
    if any(len(n.id) > 40 for n in nodes):
        raise ValueError(t("The id of a node is too long."))
    return Graph(nodes=nodes, edges=list({(e.source, e.output, e.target, e.input): e for e in edges}.values()))


def group_error(content: Graph) -> str | None:
    """Refused in a group, even unused."""
    if any(n.type in ("linked", "trigger", "call", "out") or n.type not in (*DRAWN, *DRAFTS) and not INPUTS.get(n.type, ("",)) for n in content.nodes):
        return t("A group holds neither a trigger, another group, nor a called workflow.")
    if any(INSIDE in n.id for n in content.nodes):
        return t("The id of a node is too long.")
    return next(iter(structure_errors(content)), None)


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
        gone = target.type == "action" and target.value not in config.ACTIONS and edge.input.startswith(SET)  # a plug-in taken away: its cables stay
        taken = edge.input in target.inputs or target.type == "call" and edge.input.startswith(SET)
        given = edge.output in source.outputs or source.type == "call" and edge.output.startswith(CALL_OUT)
        if not taken and not gone or not given:
            return [t("A cable cannot go from {source} to {target}.", source=source.type, target=target.type)]
    single = [(e.target, e.input) for e in graph.edges if SINGLE.fullmatch(e.input)]
    if len(set(single)) != len(single):
        return [t("A key or a value takes a single cable.")]
    # Aggregates count too: a union cannot wait for what it starts.
    return [t("The workflow loops.")] if loops(set(nodes), graph.edges) else []


def unchosen(schema: object) -> str:
    """The first key of a schema whose choices are still to be written, or ""."""
    if not isinstance(schema, dict):
        return ""
    keys = schema.get("properties")
    return next((found for name, of in (keys.items() if isinstance(keys, dict) else ()) if (found := name if isinstance(of, dict) and of.get("enum") == [] else unchosen(of))), "") or unchosen(schema.get("items"))


def value_error(node: Node) -> str | None:
    """What is wrong with the value of a node, times aside."""
    value = node.value.strip()
    if node.type in DRAFTS:
        return {"trigger": t("Choose what starts it."), "source": t("Choose what to read."), "actionable": t("Choose what to do.")}[node.type]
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
    if node.type in ("dbrows", "dbread", "dbwrite") and node.value not in config.DATABASES:
        return t("Choose a database.")
    if node.type == "dbrows" and not (node.params.get("table") and node.params.get("column")):
        return t("Choose a table.")
    if node.type in ("dbread", "dbwrite"):
        sql = node.params.get("sql", "")
        if node.type == "dbwrite" and not config.DATABASES[node.value].write:
            return t("Writing is not allowed in this database.")
        if not sql.strip():
            return t("Empty query.")
        if found := VARIABLE.search(sql):
            return t("Write :{name} instead of {found}.", name=re.sub(r"\W", "_", found[1]), found=found[0])
        if "sql" in node.names:
            return t("{name} cannot be the name of a field.", name="sql")
    if node.type == "event":
        if node.calendar not in config.CALENDARS:
            return t("Choose an event.")
        try:
            node.before()
        except ValueError:
            return t("Invalid duration.")
    if node.type == "failure" and not re.fullmatch(rf"{ANY}|\d{{1,18}}", node.value):
        return t("Choose a workflow.")
    if node.type == "call" and not re.fullmatch(r"\d{1,18}", node.value):
        return t("Choose a workflow.")
    if node.type == "agent" and not (SLUG.fullmatch(node.value) and node.value in config.AGENTS):
        return t("Choose an agent.")
    if node.type == "action" and node.value not in config.ACTIONS:
        problem = next((p for p in config.PLUGIN_PROBLEMS if node.value == f"plugin.{p['file'].rpartition('.')[0]}"), None)
        return f"{problem['file']}: {problem['text']}" if problem else t("Choose an action.")
    if node.type == "http":
        return request_error(node)
    allowed = config.settings(node.value) if node.type == "action" else node.params if node.type == "kafka" else {"if": ["field", "value"], "math": ["value"], "logs": ["minutes", "count"], "dbrows": ["table", "column", "minutes"], "dbread": ["sql", *node.names], "dbwrite": ["sql", *node.names], "event": ["before"], "collect": ["format"], "schema": ["schema"], "prompt": ["prompt"], "keyvalue": ["key", "value"], "tojson": node.inputs, **{kind: names for kind, (_, names) in TEXT.items()}}.get(node.type, [])
    if unknown := set(node.params) - set(allowed):
        return t("Unknown setting: {names}", names=", ".join(sorted(unknown)))
    if node.type == "action":
        for name in config.ACTIONS[node.value].datetimes:
            if (typed := node.params.get(name, "").strip()) and not VARIABLE.search(typed) and not config.is_moment(typed):
                return t("{name}: {value} is not a date and time.", name=name, value=typed[:50])
    if wrong := [setting.label for name, setting in node.form.items() if setting.type != "datetime" and not config.fits(setting, node.params.get(name, ""))]:
        return t("No longer a choice: {names}", names=", ".join(wrong))
    if node.value == "tisserin.email" and node.type == "action" and (typed := node.params.get("to", "").strip()) and not VARIABLE.search(typed):
        try:
            mail.recipients(typed)
        except ValueError as error:
            return str(error)
    if node.type == "keyvalue" and node.value not in ("get", "set", "remove"):
        return t("Choose an operation.")
    if node.type == "tojson" and (not re.fullmatch(r"\d{1,4}(,\d{1,4})*", node.value) or len(set(node.pairs)) != len(node.pairs)):
        return t("Add a key.")
    if node.type == "if" and node.value not in CONDITIONS:
        return t("Choose a condition.")
    if node.type == "math" and node.value not in MATH or node.type in TEXT and node.value not in TEXT[node.type][0]:
        return t("Choose an operation.")
    if node.type == "math" or node.type == "if" and node.value in ("greater", "less"):
        typed = node.params.get("value", "").strip()
        try:
            if typed and not VARIABLE.search(typed):
                number(typed)
        except ValueError as error:
            return str(error)
    if node.type == "split" and node.value == "number" and (typed := node.params.get("number", "").strip()) and not VARIABLE.search(typed):
        try:
            position(typed)
        except ValueError as error:
            return str(error)
    if node.type == "foreach" and node.value and not re.fullmatch(r"[1-9]\d{0,8}", node.value):
        return t("Invalid limit.")
    if node.type == "collect" and node.params.get("format", "json") not in ("json", "text"):
        return t("Choose a format.")
    if node.type in ("logs", "dbrows") or node.type == "collect" and node.value not in (ITEMS, ON_TRIGGER):
        try:
            node.minutes()
        except ValueError:
            return t("Invalid duration.")
    if node.type == "logs" and node.params.get("count", "") not in ("", "source"):
        return t("Choose a format.")
    if node.type in ("logs", "metric") and not value:
        return t("Empty query.")
    if node.type == "prompt" and not value:
        return t("Empty prompt.")
    if node.type == "integer" and not re.fullmatch(r"[+-]?\d{1,15}", value, re.ASCII):
        return t("Type a whole number.")
    if node.type == "json":
        try:
            json.loads(value)
        except ValueError:
            return t("Invalid JSON.")
    if node.type == "schema":
        try:
            found = parsed(value or "{}")
        except ValueError:
            return t("Invalid JSON.")
        if not isinstance(found, dict) or found.get("type") != "object" or not found.get("properties"):
            return t("Add a key.")
        if name := unchosen(found):
            return t("{name}: missing choices.", name=name)
    return None


def request_error(node: Node) -> str | None:
    if node.value not in METHODS:
        return t("Choose a method.")
    known = {"url", "body", "read", "wait", *(f"{name}{n}" for n in node.headers for name in ("header", "value"))}
    if unknown := {name for name in node.params if name not in known and not name.startswith(HOLE)}:
        return t("Unknown setting: {names}", names=", ".join(sorted(unknown)))
    if node.params.get("wait", "") not in ("", CALLBACK):
        return t("Unknown setting: {names}", names="wait")
    if (url := node.params.get("url", "").strip()) and not re.match(r"https?://|\{\{", url):
        return t("The address starts with http:// or https://.")
    for n in node.headers:
        if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", node.params[f"header{n}"].strip()):
            return t("Missing or wrong name of a header.")
    if node.value != "GET" and (body := node.params.get("body", "").strip()).startswith("{") and not body.startswith("{{") and not is_json(body):
        return t("Invalid JSON.")
    return None


def given_at_start(graph: Graph) -> set[str] | None:
    """The fields that the starts of a workflow know. None with an alert: its labels can be anything."""
    if any(n.type == "alert" for n in graph.nodes):
        return None
    return {name for n in graph.nodes for name in (n.params if n.type == "kafka" else EVENT_FIELDS if n.type == "event" else FAILURE_FIELDS if n.type == "failure" else config.SIGNALS[n.value].fields if n.type == "signal" and n.value in config.SIGNALS else ())}


def activation_errors(graph: Graph, known: set[tuple[str, str]] = frozenset()) -> list[dict]:
    """What keeps a workflow from running, node by node. A node that is off is checked as if it were on, its settings aside. known: dates (node, value) accepted earlier, which may be past now."""
    errors = []

    def add(node: Node | None, text: str) -> None:
        errors.append({"node": node and node.id, "text": text})

    sources, given = graph.sources(), given_at_start(graph)
    paths = [graph.reachable(node.id, output) for node, output in sources]
    reached = set().union(*(path for (node, _), path in zip(sources, paths) if node.type != "collect"))
    for _ in graph.nodes:  # a "collect" starts nothing when nothing reaches it
        reached = reached.union(*(path for (node, _), path in zip(sources, paths) if node.type == "collect" and node.id in reached))
    called = any(n.type == "in" for n in graph.nodes)
    for node, _ in sources if called else []:
        if node.type == "collect" and not node.off:
            add(node, t("A called workflow cannot wait here: nothing would come back."))
        elif node.type != "in" and not node.off:
            add(node, t("With an In, nothing else starts this workflow."))
    for node in graph.nodes:
        if node.type == "out" and not called:
            add(node, t("Needs an In."))
        if node.type == "action" and node.value == RETRY and not node.off and not any(n.type == "failure" for n in graph.nodes):
            add(node, t("Needs a Workflow trigger."))
        if node.type in DRAFTS and not node.off:
            add(node, value_error(node))
            continue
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
        if not outgoing and (node.type not in ENDS or node.type == "agent" and not inputs):
            add(node, t("Output not connected."))
        if graph.static(node):
            if any(e.fires and graph.node(e.target).type not in ASSEMBLED for e in outgoing):
                add(node, t("Another In already starts this workflow: this one only brings data.") if node.type == "in" else t("Nothing starts it."))
        elif node.type == "union" and not any(e.fires for e in inputs):
            add(node, t("Missing trigger."))
        elif node.type in (*ASSEMBLED, "foreach", "collect", "preview", "out") and not inputs or node.type in ("action", "call", "dbwrite", "if", "math", "bool", "keyvalue", *TEXT) and not any(e.fires for e in inputs) or node.type == "dbread" and inputs and not any(e.fires for e in inputs):
            add(node, t("Input not connected."))
        elif node.type == "collect" and node.value == ON_TRIGGER and {e.input for e in inputs} != {"", NOW}:
            add(node, t("Missing trigger.") if any(e.input == "" for e in inputs) else t("Input not connected."))
        elif node.type in ASSEMBLED and not any(e.fires and not graph.static(graph.node(e.source)) for e in inputs):
            add(node, t("Nothing starts it."))
        elif inputs and node.id not in reached and any(not graph.static(graph.node(e.source)) for e in inputs if e.fires):
            add(node, t("Nothing starts it."))
        if not node.off and any(name.startswith("key") and not node.params.get(name, "").strip() and not any(e.input == name for e in inputs)
                                for name in node.inputs):
            add(node, t("Missing key."))
        if not node.off and (node.type == "if" and "value" in node.inputs or node.type == "math" and node.value != "round") and not (
                node.params.get("value", "").strip() or any(e.input == "value" for e in inputs)):
            add(node, t("Missing value."))
        for name, text in (("separator", t("Missing separator.")), ("number", t("Missing number.")), ("find", t("Missing text to find."))):
            if not node.off and node.type in TEXT and name in node.inputs and not node.params.get(name) and not any(e.input == name for e in inputs):
                add(node, text)
        if not node.off and (missing := [node.form[name].label if node.form else name for name, default in node.fields.items() if default is None and not node.params.get(name, "").strip()
                                         and not any(e.input == SET + name for e in inputs) and (node.form or given is not None and name not in given)]):
            add(node, t("Missing: {names}", names=", ".join(missing)))
        if not node.off and node.type == "http":
            wired = {e.input for e in inputs}
            if "url" not in wired and not node.params.get("url", "").strip():
                add(node, t("Missing address."))
            if missing := [name for name, default in node.holes(wired).items() if default is None and HOLE + name not in wired and not node.params.get(HOLE + name, "").strip()
                           and given is not None and name not in given]:
                add(node, t("Missing: {names}", names=", ".join(missing)))
        if graph.gathers(node) and node.type != "collect":
            brought = [e for e in inputs if not e.fires]
            if not brought and node.type in ("union", "bool") and not node.off:
                add(node, t("Missing data."))
            for edge in brought:
                source = graph.node(edge.source)
                if not graph.static(source) and any(e.fires for e in inputs) and not any(
                        node.id in path and source.id in path and (start.id != source.id or output == edge.output)
                        for (start, output), path in zip(sources, paths)):
                    add(node, t("Trigger and data never come from the same start."))
                    break
    if not any(n.type in ENDS and graph.inputs(n.id) for n in graph.nodes):
        add(None, t("This workflow leads to no agent, action or preview."))
    return errors
