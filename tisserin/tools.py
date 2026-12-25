"""Running agents and actions, wherever they are: a command, an address, a Kafka topic, or Grafana."""
import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import quote

import httpx

from . import config, kafka, mail, monitoring
from .config import Target
from .graph import Node, fill
from .i18n import t
from .web import MAX_BYTES, body

log = logging.getLogger("tisserin.tools")
# Not passed on to commands.
SECRETS = {"DATABASE_URL", "GRAFANA_TOKEN", "LOKI_TOKEN", "PROMETHEUS_TOKEN", "SMTP_USERNAME", "SMTP_PASSWORD"}


UNREACHABLE = "unreachable"  # the tool got nothing: it can be asked again


@dataclass
class Answer:
    status: str = "done"  # done, failed or unreachable
    result: str = ""
    error: str = ""
    url: str = ""


@dataclass
class Job:
    """One step to run. id: "<run>:<step>", sent back by a tool that answers later."""
    id: str
    node: Node
    target: Target
    text: str
    context: dict[str, str]
    brought: dict[str, str] = field(default_factory=dict)  # the fields that came by a cable

    def __post_init__(self) -> None:
        if self.target.form is not None:
            return self.fill_form(self.target.form)
        if self.node.type == "agent" and not self.text.strip():
            raise ValueError(t("No text to send to this agent."))
        # A setting left empty takes the value of the same name in what started the workflow.
        given = {name: fill(value, self.known) for name, value in self.node.params.items() if value.strip()}
        names = config.settings(self.node.value) if self.node.type == "action" else self.target.settings
        self.params = {name: given.get(name, self.context.get(name, default or "")) for name, default in names.items()}
        if missing := [name for name, default in self.target.settings.items() if default is None and name not in given and name not in self.context]:
            raise ValueError(t("Missing: {names}", names=", ".join(missing)))

    def fill_form(self, form: dict[str, config.Setting]) -> None:
        """What a cable brings, or else what is typed, or else the default. Nothing is taken from the start unless {{name}} asks for it."""
        self.params, known = {}, self.known
        for name, setting in form.items():
            value = self.brought.get(name, "").strip() or fill(self.node.params.get(name, ""), known).strip() or setting.default or ""
            if not value and setting.first_line:
                value, self.text = first_line(self.text)
            self.params[name] = value
        if missing := [setting.label for name, setting in form.items() if setting.default is None and not self.params[name]]:
            raise ValueError(t("Missing: {names}", names=", ".join(missing)))

    @property
    def known(self) -> dict[str, str]:
        return {**self.context, "text": self.text}

    def request(self) -> dict:
        given = {"id": self.id, self.node.type: self.node.value, "text": self.text, "at": datetime.now(timezone.utc).isoformat()}
        if self.target.fields:
            return {name: fill(text, {**self.context, **self.params, **given}) for name, text in self.target.fields.items()}
        if self.target.body is not None:
            return self.shaped(self.target.body, {**self.params, **given})
        return {**given, "params": self.params, "callback": f"{config.PUBLIC_URL}/api/finished"}


    def shaped(self, body: object, known: dict[str, str]) -> object:
        """The JSON of a plug-in. Checkboxes alone in a text become a list."""
        if isinstance(body, dict):
            return {key: self.shaped(value, known) for key, value in body.items()}
        if isinstance(body, list):
            return [self.shaped(value, known) for value in body]
        if not isinstance(body, str):
            return body
        if (alone := config.VARIABLE.fullmatch(body.strip())) and (setting := self.target.form.get(alone[1])) and setting.type == "checkboxes":
            return [choice for choice in known[alone[1]].split(",") if choice]
        return fill(body, known)


def first_line(text: str) -> tuple[str, str]:
    """A title and the rest: the first line, without its marks. One that is long, or alone, also stays in the text."""
    line, _, rest = text.strip().partition("\n")
    title = re.sub(r"^(subject|objet)\s*:\s*", "", line.strip().lstrip("#").strip().strip("*").strip(), flags=re.I).strip("*").strip()
    if len(title) > 150:
        return title[:149].rstrip() + "…", text
    return title, rest.strip() or text


class Runner:
    def __init__(self, finished: Callable[[Job, Answer | None], None]) -> None:
        """finished(job, answer): answer is None when the tool will answer later."""
        self.finished = finished
        self.pool = ThreadPoolExecutor(config.WORKERS, thread_name_prefix="tool")
        self.readers = ThreadPoolExecutor(4, thread_name_prefix="read")  # apart: long agents do not make a metric wait
        self.processes: dict[str, subprocess.Popen] = {}
        self.cancelled: set[str] = set()
        self.lock = threading.Lock()

    def submit(self, job: Job) -> None:
        (self.readers if job.target.kind == "read" else self.pool).submit(self.run, job)

    def run(self, job: Job) -> None:
        try:
            answer = {"command": self.command, "http": self.http, "grafana": self.grafana, "email": self.email, "read": self.read}[job.target.kind](job)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            answer = Answer(UNREACHABLE, error=str(error) or type(error).__name__)
        except (ValueError, OSError, httpx.HTTPError, httpx.InvalidURL) as error:
            answer = Answer("failed", error=str(error) or type(error).__name__)
        except Exception as error:
            log.exception("%s failed", job.node.value)
            answer = Answer("failed", error=type(error).__name__)
        for attempt in range(5):  # the answer must not be lost to a short database outage
            try:
                return self.finished(job, answer)
            except Exception:
                log.exception("answer of %s not saved", job.node.value)
                time.sleep(2 ** attempt)

    def command(self, job: Job) -> Answer:
        """The text on standard input, the answer on standard output. No shell: a value cannot become a command."""
        filled = {**job.known, **job.params}
        args = [fill(arg, filled) for arg in job.target.command]
        kept = {k: v for k, v in os.environ.items() if k not in SECRETS and not k.startswith("TISSERIN_")}
        run_id = job.id.split(":")[0]
        with self.lock:
            if run_id in self.cancelled:
                return Answer("failed", error=t("Cancelled"))
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                       env={**kept, **job.target.env, "TISSERIN_ID": job.id})
            self.processes[job.id] = process
        try:
            out, err = process.communicate(job.text.encode(), timeout=config.TIMEOUT)
        except subprocess.TimeoutExpired:
            kill(process)
            process.communicate()
            raise ValueError(t("Stopped after {minutes} min", minutes=config.TIMEOUT // 60))
        finally:
            with self.lock:
                self.processes.pop(job.id, None)
        result = out[:MAX_BYTES].decode("utf-8", "replace").replace("\x00", "").strip()
        if process.returncode:
            detail = err.decode("utf-8", "replace").replace("\x00", "").strip()[-1000:] or result[-1000:]
            return Answer("failed", result, t("Exit code {code}", code=process.returncode) + (f": {detail}" if detail else ""))
        return Answer(result=result)

    def http(self, job: Job) -> Answer | None:
        filled = {name: quote(value, safe="") for name, value in {**job.known, **job.params}.items()}
        end = time.monotonic() + config.TIMEOUT
        with httpx.stream(job.target.method, fill(job.target.url, filled), json=job.request(), timeout=httpx.Timeout(config.TIMEOUT, connect=20),
                          headers={"user-agent": "tisserin", "idempotency-key": job.id, **job.target.headers}) as answer:
            text = body(answer, end)
            if not answer.is_success:
                problem = refusal(text) or f"HTTP {answer.status_code}{': ' + text[:400] if text else ''}"
                if answer.status_code == 503:
                    return Answer(UNREACHABLE, error=problem)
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

    def grafana(self, job: Job) -> Answer:
        return Answer(result=monitoring.BUILT_IN[job.node.value](job.context, job.params, job.text))

    def read(self, job: Job) -> Answer:
        node = job.node
        try:
            query = fill(node.value.strip(), job.context, quoted=True)
            return Answer(result=monitoring.logs(query, node.minutes()) if node.type == "logs" else monitoring.metric(query))
        except monitoring.ERRORS as problem:
            return Answer("failed", error=f"{node.value}: {problem or type(problem).__name__}")

    def email(self, job: Job) -> Answer:
        message = mail.compose(mail.recipients(job.params["to"]), job.params["subject"], job.text, job.id)
        try:
            server = mail.connect()
        except OSError as error:  # nothing was sent: it can be tried again
            return Answer(UNREACHABLE, error=str(error) or type(error).__name__)
        mail.send(server, message)
        return Answer()

    def stop(self, run_id: str) -> None:
        """A cancelled run: its commands are killed."""
        with self.lock:
            self.cancelled.add(run_id)
            for job_id, process in self.processes.items():
                if job_id.startswith(f"{run_id}:"):
                    kill(process)

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.readers.shutdown(wait=False, cancel_futures=True)
        with self.lock:
            for process in self.processes.values():
                kill(process)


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


def parse_answer(found: dict) -> Answer:
    """{result, error, status, url}, all optional."""
    values = {k: (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)).replace("\x00", "")
              for k in ("status", "result", "error", "url") if (v := found.get(k)) is not None}
    failed = values.get("status", "done") != "done" or "status" not in values and bool(values.get("error"))
    url = values.get("url", "")
    return Answer("failed" if failed else "done", values.get("result", ""), values.get("error", "") or (t("Stopped") if values.get("status") == "stopped" else t("The tool refused.") if failed else ""),
                  url if url.startswith(("http://", "https://")) else "")


def send(job: Job) -> None:
    kafka.send(job.target.topic, job.request())
