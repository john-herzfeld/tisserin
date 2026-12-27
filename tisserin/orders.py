"""What a step asks of a worker: everything is filled in here, so that the worker needs nothing else."""
import json
import re
from urllib.parse import quote, urlsplit

from . import config
from .config import Target
from .graph import HOLE, READ, Node
from .i18n import t
from .queues import Task
from .texts import MAX_BYTES, fill, fill_json, is_json


def prepare(task_id: str, run_id: str, node: Node, text: str, context: dict[str, str], brought: dict[str, str]) -> tuple[Task, bool]:
    """The task, and whether it is a light one. brought: the fields that came by a cable. ValueError when something is missing."""
    if node.type in ("dbread", "dbwrite"):
        if node.value not in config.DATABASES:
            raise ValueError(t("no longer configured"))
        return Task(task_id, node.type, node.value, node.params["sql"], values(node, context, brought), run_id=run_id), node.type == "dbread"
    if node.type in READ:
        query = fill(node.value.strip(), context, quoted=True)
        return Task(task_id, node.type, query, params={"minutes": str(node.minutes()), "count": node.params.get("count", "")} if node.type == "logs" else {}, run_id=run_id), True
    if node.type == "http":
        return request(task_id, run_id, node, context, brought), False
    target = (config.AGENTS if node.type == "agent" else config.ACTIONS).get(node.value)
    if not target:
        raise ValueError(t("no longer configured"))
    if target.form is not None:
        text, params = form(target, node, text, context, brought)
    else:
        params = settings(target, node, text, context, brought)
    for name in target.datetimes:
        if params.get(name) and not config.is_moment(params[name]):
            raise ValueError(t("{name}: {value} is not a date and time.", name=name, value=params[name][:50]))
    # What Tisserin does in Grafana is about the alert that started the run, and a retry about the run that did.
    return Task(task_id, node.type, node.value, text, params, context if target.kind in ("grafana", "retry") else {}, run_id), target.kind == "kafka"


def request(task_id: str, run_id: str, node: Node, context: dict[str, str], brought: dict[str, str]) -> Task:
    """An HTTP request, ready to be sent. A {{name}} is worth what a cable brings, or what is typed, or the field of the same name in what
    started the workflow, or its default. What a cable brings instead of a text goes as it is: only {{id}} is replaced in the body."""
    known = {}
    for name, default in node.holes(brought).items():
        typed = node.params.get(HOLE + name, "")
        known[name] = brought[HOLE + name] if HOLE + name in brought else fill(typed, context) if typed.strip() else context.get(name, default)
    if missing := [name for name, value in known.items() if value is None]:
        raise ValueError(t("Missing: {names}", names=", ".join(missing)))
    known["id"] = task_id
    url = brought["url"].strip() if "url" in brought else address(node.params.get("url", "").strip(), known)
    try:
        found = urlsplit(url)
        valid = found.scheme in ("http", "https") and bool(found.hostname) and not re.search(r"[\s\x00-\x1f]", url)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(t("{url} is not an address.", url=url[:200] or "“”"))
    headers = {node.params[f"header{n}"].strip(): (brought[f"value{n}"] if f"value{n}" in brought else fill(node.params.get(f"value{n}", ""), known)).strip() for n in node.headers}
    if wrong := [name for name, value in headers.items() if not value.isascii() or re.search(r"[\x00-\x1f\x7f]", value)]:
        raise ValueError(t("{names}: a header is a single line, without accents.", names=", ".join(wrong)))
    typed = node.params.get("body", "")
    body = "" if node.value == "GET" else re.sub(r"\{\{\s*id\s*\}\}", lambda _: task_id, brought["body"]) if "body" in brought else (fill_json if is_json(typed) else fill)(typed, known)
    if len(body.encode()) > MAX_BYTES:
        raise ValueError(t("Text over 900 kB."))
    if "body" not in brought and typed.strip() and is_json(typed) and not is_json(body):
        raise ValueError(t("Invalid JSON."))
    read = brought["read"] if "read" in brought else fill(node.params.get("read", ""), context)
    return Task(task_id, "http", node.value, body, {"url": url, "headers": json.dumps(headers), "read": read.strip(), "wait": node.params.get("wait", "")}, run_id=run_id)


def address(text: str, known: dict[str, str]) -> str:
    """A value cannot change where the request goes, unless the address begins with it."""
    first = config.VARIABLE.match(text)
    start = first.end() if first else 0
    return fill(text[:start], known).strip() + fill(text[start:], {name: quote(value, safe="") for name, value in known.items()})


def values(node: Node, context: dict[str, str], brought: dict[str, str]) -> dict[str, str]:
    """What the :names of a query are worth: brought by a cable, or typed, or else the field of the same name in what started the workflow."""
    found = {name: brought[name] if name in brought else fill(node.params[name], context) if node.params.get(name, "").strip() else context.get(name) for name in node.names}
    if missing := [name for name, value in found.items() if value is None]:
        raise ValueError(t("Missing: {names}", names=", ".join(missing)))
    return found


def settings(target: Target, node: Node, text: str, context: dict[str, str], brought: dict[str, str]) -> dict[str, str]:
    if node.type == "agent" and not text.strip():
        raise ValueError(t("No text to send to this agent."))
    # A setting left empty takes the value of the same name in what started the workflow; not when a cable was to bring it.
    given = {name: fill(value, {**context, "text": text}) for name, value in node.params.items() if value.strip() and name not in brought}
    given |= {name: value.strip() for name, value in brought.items() if value.strip()}
    names = config.settings(node.value) if node.type == "action" else target.settings
    found = {name: given.get(name, default if name in brought else context.get(name, default)) for name, default in names.items()}
    if missing := [name for name, value in found.items() if value is None]:
        raise ValueError(t("Missing: {names}", names=", ".join(missing)))
    return found


def form(target: Target, node: Node, text: str, context: dict[str, str], brought: dict[str, str]) -> tuple[str, dict[str, str]]:
    """What a cable brings, or else what is typed, or else the default. Nothing is taken from the start unless {{name}} asks for it."""
    params, known = {}, {**context, "text": text}
    for name, setting in target.form.items():
        value = brought.get(name, "").strip() or fill(node.params.get(name, ""), known).strip() or setting.default or ""
        if not value and setting.first_line:
            value, text = first_line(text)
        params[name] = value
    if missing := [setting.label for name, setting in target.form.items() if setting.default is None and not params[name]]:
        raise ValueError(t("Missing: {names}", names=", ".join(missing)))
    return text, params


def first_line(text: str) -> tuple[str, str]:
    """A title and the rest: the first line, without its marks. One that is long, or alone, also stays in the text."""
    line, _, rest = text.strip().partition("\n")
    title = re.sub(r"^(subject|objet)\s*:\s*", "", line.strip().lstrip("#").strip().strip("*").strip(), flags=re.I).strip("*").strip()
    if len(title) > 150:
        return title[:149].rstrip() + "…", text
    return title, rest.strip() or text
