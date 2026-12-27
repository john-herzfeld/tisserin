"""Doing the tasks, in a worker: a command, an address, a Kafka topic, an email, Grafana, a database, or reading metrics, logs and calendars.
Nothing here knows what a workflow is."""
import hashlib
import json
import logging
import os
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from . import config, databases, kafka, mail, monitoring
from .config import Target
from .i18n import t
from .queues import Answer, Task, parse_answer
from .texts import MAX_BYTES, fill, pick
from .web import SECONDS, body

log = logging.getLogger("tisserin.tools")
# Not passed on to commands.
SECRETS = {"DATABASE_URL", "GRAFANA_TOKEN", "LOKI_TOKEN", "PROMETHEUS_TOKEN", "SMTP_USERNAME", "SMTP_PASSWORD"}
QUERY = """<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-data/></d:prop>
<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"><c:time-range start="{start}" end="{end}"/></c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>"""


def known(task: Task) -> dict[str, str]:
    """What the {{names}} of a target are worth."""
    return {**task.params, "id": task.id, task.tool: task.name, "text": task.text, "at": datetime.now(timezone.utc).isoformat()}


def request(task: Task, target: Target) -> dict:
    """The JSON a tool gets."""
    values = known(task)
    if target.fields:
        return {name: fill(text, values) for name, text in target.fields.items()}
    if target.body is not None:
        return shaped(target.body, values, target)
    return {"id": task.id, task.tool: task.name, "text": task.text, "at": values["at"], "params": task.params, "callback": f"{config.PUBLIC_URL}/api/finished"}


def shaped(content: object, values: dict[str, str], target: Target) -> object:
    """The JSON of a plug-in. Checkboxes alone in a text become a list."""
    if isinstance(content, dict):
        return {key: shaped(value, values, target) for key, value in content.items()}
    if isinstance(content, list):
        return [shaped(value, values, target) for value in content]
    if not isinstance(content, str):
        return content
    if (alone := config.VARIABLE.fullmatch(content.strip())) and (setting := target.form.get(alone[1])) and setting.type == "checkboxes":
        return [choice for choice in values[alone[1]].split(",") if choice]
    return fill(content, values)


class Tools:
    def __init__(self) -> None:
        self.processes: dict[str, subprocess.Popen] = {}
        self.closed = False
        self.lock = threading.Lock()

    def do(self, task: Task) -> Answer | None:
        """None: the tool will answer later."""
        try:
            if task.tool in OWN:
                return OWN[task.tool](task)
            target = (config.AGENTS if task.tool == "agent" else config.ACTIONS).get(task.name)
            if not target:
                raise ValueError(f"{task.name}: {t('no longer configured')}")
            return {"command": self.command, "http": self.http, "kafka": message, "grafana": grafana, "email": email, "retry": retry}[target.kind](task, target)
        except (httpx.ConnectError, httpx.ConnectTimeout, databases.Unreachable) as error:
            return Answer("unreachable", error=str(error) or type(error).__name__)
        except (ValueError, OSError, httpx.HTTPError, httpx.InvalidURL) as error:
            return Answer("failed", error=str(error) or type(error).__name__)
        except Exception as error:
            log.exception("%s failed", task.name)
            return Answer("failed", error=type(error).__name__)

    def command(self, task: Task, target: Target) -> Answer:
        """The text on standard input, the answer on standard output. No shell: a value cannot become a command."""
        args = [fill(arg, known(task)) for arg in target.command]
        kept = {k: v for k, v in os.environ.items() if k not in SECRETS and not k.startswith("TISSERIN_")}
        with self.lock:
            if self.closed:
                return Answer("failed", error=t("Cancelled"))
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                       env={**kept, **target.env, "TISSERIN_ID": task.id})
            self.processes[task.id] = process
        try:
            out, err = process.communicate(task.text.encode(), timeout=config.TIMEOUT)
        except subprocess.TimeoutExpired:
            kill(process)
            process.communicate()
            raise ValueError(t("Stopped after {minutes} min", minutes=config.TIMEOUT // 60))
        finally:
            with self.lock:
                self.processes.pop(task.id, None)
        result = out[:MAX_BYTES].decode("utf-8", "replace").replace("\x00", "").strip()
        if process.returncode:
            detail = err.decode("utf-8", "replace").replace("\x00", "").strip()[-1000:] or result[-1000:]
            return Answer("failed", result, t("Exit code {code}", code=process.returncode) + (f": {detail}" if detail else ""))
        return Answer(result=result)

    def http(self, task: Task, target: Target) -> Answer | None:
        filled = {name: quote(value, safe="") for name, value in known(task).items()}
        end = time.monotonic() + config.TIMEOUT
        with httpx.stream(target.method, fill(target.url, filled), json=request(task, target), timeout=httpx.Timeout(config.TIMEOUT, connect=20),
                          headers={"user-agent": "tisserin", "idempotency-key": task.id, **target.headers}) as answer:
            text = body(answer, end)
            if not answer.is_success:
                problem = refusal(text) or f"HTTP {answer.status_code}{': ' + text[:400] if text else ''}"
                if answer.status_code == 503:
                    return Answer("unreachable", error=problem)
                raise ValueError(problem)
            if answer.status_code == 202:
                return None
        try:
            found = json.loads(text)
        except ValueError:
            return Answer(result=text.strip())
        if not isinstance(found, dict) or not {"result", "error"} & set(found):
            return Answer(result=text.strip())
        return parse_answer(found)

    def stop(self, task_id: str) -> None:
        """A cancelled task: its command is killed."""
        with self.lock:
            if process := self.processes.get(task_id):
                kill(process)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            for process in self.processes.values():
                kill(process)


def message(task: Task, target: Target) -> None:
    """The tool knows a message sent twice by its id."""
    try:
        kafka.send(target.topic, request(task, target))
    except RuntimeError as error:
        return Answer("unreachable", error=f"{task.name}: {error}")
    except ValueError as error:
        raise ValueError(f"{task.name}: {error}") from error


def retry(task: Task, _: Target) -> Answer:
    from . import failures  # only here: the rest of a worker knows nothing of workflows
    failures.retry(task.context.get("run", ""))
    return Answer()


def grafana(task: Task, _: Target) -> Answer:
    return Answer(result=monitoring.BUILT_IN[task.name](task.context, task.params, task.text))


def email(task: Task, _: Target) -> Answer:
    composed = mail.compose(mail.recipients(task.params["to"]), task.params["subject"], task.text, task.id)
    try:
        server = mail.connect()
    except OSError as error:  # nothing was sent: it can be tried again
        return Answer("unreachable", error=str(error) or type(error).__name__)
    mail.send(server, composed)
    return Answer()


def logs(task: Task) -> Answer:
    return read(task, monitoring.count_logs if task.params.get("count") else monitoring.logs, int(task.params["minutes"]))


def metric(task: Task) -> Answer:
    return read(task, monitoring.metric)


def read(task: Task, reading, *args) -> Answer:
    try:
        return Answer(result=reading(task.name, *args))
    except monitoring.ERRORS as problem:
        return Answer("failed", error=f"{task.name}: {problem or type(problem).__name__}")


def calendar(task: Task) -> Answer:
    """The iCalendar objects, unless they are those already held. An address in .ics is a file; any other, a CalDAV calendar."""
    try:
        target = config.CALENDARS[task.name]
        is_file = target.url.split("?")[0].endswith(".ics") or "?" in target.url
        with httpx.stream("GET" if is_file else "REPORT", target.url, timeout=SECONDS, follow_redirects=is_file,
                          headers={"user-agent": "tisserin", **({} if is_file else {"depth": "1", "content-type": "application/xml"}), **target.headers},
                          content=None if is_file else QUERY.format(start=task.params["start"], end=task.params["end"])) as answer:
            if not answer.is_success:
                raise ValueError(f"HTTP {answer.status_code}")
            content = b""
            for chunk in answer.iter_bytes():
                content += chunk
                if len(content) > 10 * MAX_BYTES:
                    raise ValueError("calendar over 9 MB")
        objects = [content.decode("utf-8", "replace")] if is_file else [
            found.text for found in ElementTree.fromstring(content).iter("{urn:ietf:params:xml:ns:caldav}calendar-data") if found.text]
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, ValueError, ElementTree.ParseError) as error:
        return Answer("failed", error=str(error) or type(error).__name__)
    held = hashlib.sha256("\0".join(sorted(objects)).encode("utf-8", "replace")).hexdigest()
    return Answer(result=json.dumps({"held": held} if held == task.params["held"] else {"held": held, "objects": objects}))


def query(task: Task) -> Answer:
    if not (base := config.DATABASES.get(task.name)):
        raise ValueError(f"{task.name}: {t('no longer configured')}")
    return Answer(result=(databases.read if task.tool == "dbread" else databases.write)(base, task.text, task.params))


def rows(task: Task) -> Answer:
    """The new rows of a table. When the database does not answer, the next look will do."""
    try:
        found = databases.new_rows(config.DATABASES[task.name], task.params["table"], task.params["column"], json.loads(task.params["position"]))
    except (KeyError, ValueError) as error:
        return Answer("failed", error=str(error) if isinstance(error, ValueError) else t("no longer configured"))
    return Answer(result=json.dumps({**task.params, **found}))


def web_request(task: Task) -> Answer | None:
    """The request of an HTTP node. None: the answer comes later, on /api/finished."""
    url, headers = httpx.URL(task.params["url"]), httpx.Headers({"user-agent": "tisserin"})
    if task.name != "GET":
        headers["idempotency-key"] = task.id
    if task.text:
        headers["content-type"] = "application/json" if is_json(task.text) else "text/plain; charset=utf-8"
    typed, own = json.loads(task.params["headers"]), credentials(url)
    headers.update(typed)
    headers.update(own)
    end = time.monotonic() + config.TIMEOUT
    # A redirection could take the headers elsewhere.
    with httpx.stream(task.name, url, content=task.text.encode() or None, headers=headers, timeout=httpx.Timeout(config.TIMEOUT, connect=20),
                      follow_redirects=task.name == "GET" and not typed and not own) as answer:
        text = body(answer, end)
    if not answer.is_success:
        problem = refusal(text) or f"HTTP {answer.status_code}{': ' + text[:400] if text else ''}"
        return Answer("unreachable" if answer.status_code == 503 else "failed", error=problem)
    if task.params["wait"]:
        if problem := refusal(text):
            raise ValueError(problem)
        return None
    return Answer(result=pick(text, task.params["read"]))


def is_json(text: str) -> bool:
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


def credentials(url: httpx.URL) -> dict[str, str]:
    """The headers kept in the environment of the workers for this address, and what is under it."""
    found: dict[str, str] = {}
    parts = url.path.split("/")
    if url.userinfo or ".." in parts or "." in parts:
        return found
    for target in sorted(config.HTTP.values(), key=lambda target: len(target.url)):
        known = httpx.URL(target.url)
        under = known.path.rstrip("/")
        if (known.scheme, known.host, known.port) == (url.scheme, url.host, url.port) and (url.path == under or url.path.startswith(under + "/")):
            found |= target.headers
    return found


OWN = {"http": web_request, "logs": logs, "metric": metric, "calendar": calendar, "dbread": query, "dbwrite": query, "dbrows": rows}


def refusal(text: str) -> str:
    """The reason a tool gives in {"error": "…"}."""
    try:
        found = json.loads(text)
    except ValueError:
        return ""
    return found["error"][:1000].replace("\x00", "") if isinstance(found, dict) and isinstance(found.get("error"), str) else ""


def kill(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
