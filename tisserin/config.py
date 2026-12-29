"""Everything that is yours: agents, actions, signals, monitoring, access. It comes from the environment (see .env.example), then from the
settings page, whose values take the place of those (settings.py). Read config.NAME each time: it may change while Tisserin runs."""
import os
import re
import shlex
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from . import i18n

VARIABLE = re.compile(r"\{\{\s*([\w.-]+)\s*(?:=([^{}]*))?\}\}")  # {{name}}, or {{name=default}}
TYPED = re.compile(r"\{\{\s*([\w.-]+)\s*:\s*(\w+)\s*((?:=[^{}]*)?)\}\}")  # {{name:datetime}}, where a tool is declared
TYPES = ("text", "datetime")  # what is typed, or brought by a cable
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
RESERVED = {"at", "labels"}
GIVEN = {"id", "at", "text", "agent", "action"}  # known without being set
ALERT = "grafana.alert"


class ConfigError(SystemExit):
    pass


VALUES: ContextVar[Mapping[str, str]] = ContextVar("values", default=os.environ)  # what is being read


def env(name: str, default: str = "") -> str:
    return VALUES.get().get(name, "").strip() or default


def number(name: str, default: int) -> int:
    value = env(name, str(default))
    if not value.isdigit() or int(value) < 1:
        raise ConfigError(f"{name}={value}: a whole number above 0 is expected")
    return int(value)


@dataclass(frozen=True)
class Setting:
    """A field of an action that describes its own."""
    label: str
    type: str = "text"  # text, datetime, choice or checkboxes
    choices: dict[str, str] = field(default_factory=dict)  # {value: what is shown}
    default: str | None = None  # None: it must be set
    first_line: bool = False  # left empty, it takes the first line of the text, which leaves the text


ICONS = ("action", "mail", "message", "alert", "calendar", "note", "search")  # those of web/src/icons.jsx a plug-in can take


@dataclass(frozen=True)
class Target:
    """Where an agent or an action runs: a command, an address, a Kafka topic, or something built in."""
    kind: str
    command: tuple[str, ...] = ()
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    topic: str = ""
    fields: dict[str, str] = field(default_factory=dict)  # kafka: what to send, when it is not the usual JSON
    # Plug-ins, and what is built in the same way.
    title: str = ""
    icon: str = "action"  # one of ICONS
    form: dict[str, Setting] | None = None
    method: str = "POST"
    body: object = None  # http: the JSON to send, when it is not the usual one
    env: dict[str, str] = field(default_factory=dict)
    passes: bool = False  # the text goes on, instead of the answer
    typed: dict[str, str] = field(default_factory=dict)  # the type of its {{names}}, when it is not text

    @property
    def datetimes(self) -> list[str]:
        return [name for name, kind in ({k: s.type for k, s in self.form.items()} if self.form is not None else self.typed).items() if kind == "datetime"]

    @property
    def settings(self) -> dict[str, str | None]:
        """The {{names}} it uses, set in the node or taken from what started the workflow, with their default."""
        if self.form is not None:
            return {name: setting.default for name, setting in self.form.items()}
        found: dict[str, str | None] = {}
        for match in VARIABLE.finditer(" ".join((*self.command, self.url, *self.fields.values()))):
            if match[1] not in GIVEN and found.get(match[1]) is None:
                found[match[1]] = match[2]
        return found


@dataclass(frozen=True)
class Signal:
    """What an application may announce. fields: {name: path in the JSON it sends}."""
    fields: dict[str, str]


@dataclass(frozen=True)
class Database:
    type: str  # one of DATABASE_TYPES
    host: str
    port: int | None
    name: str
    user: str = ""
    password: str = field(default="", repr=False)
    options: dict[str, str] = field(default_factory=dict)  # for the driver: sslmode…
    write: bool = False

    @property
    def address(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}" if self.port else host

    @property
    def place(self) -> str:
        return f"{self.type}://{self.address}/{self.name}"


DATABASE_TYPES = {"postgresql": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB"}


def parse_database(name: str, value: str) -> Database:
    """postgresql://user:password@host:5432/name, then | write when workflows may change it."""
    address, *rest = (part.strip() for part in value.split(" | "))
    try:
        parts = urlsplit(address)
        kind, port = {"postgres": "postgresql"}.get(parts.scheme, parts.scheme), parts.port
    except ValueError:
        kind, parts, port = "", None, None
    if kind not in DATABASE_TYPES or not parts.hostname or not parts.path.strip("/") or rest not in ([], ["write"]):
        raise ConfigError(f"{name}: expected postgresql://user:password@host/database, mysql://… or mariadb://…, then | write to allow changes")
    return Database(kind, parts.hostname, port, unquote(parts.path[1:]), unquote(parts.username or ""), unquote(parts.password or ""), dict(parse_qsl(parts.query)), bool(rest))


def parse_topic(name: str, value: str) -> Target:
    """kafka:<topic>, then what its messages hold: kafka:<topic> | field=text with {{names}}, field=…"""
    if not env("KAFKA_BOOTSTRAP"):
        raise ConfigError(f"{name}: set KAFKA_BOOTSTRAP to use a Kafka topic")
    topic, _, fields = (part.strip() for part in value.removeprefix("kafka:").partition(" | "))
    parts = [part.partition("=") for part in re.split(r",\s*(?=\w+=)", fields) if part]
    if not topic or any(not re.fullmatch(r"\w+", key.strip()) or not equal for key, equal, _ in parts):
        raise ConfigError(f"{name}: expected kafka:topic | field={{{{text}}}}, field=…")
    return Target("kafka", topic=topic, fields={key.strip(): text.strip() for key, _, text in parts})


def parse_target(name: str, value: str) -> Target:
    typed = {m[1]: m[2] for m in TYPED.finditer(value)}
    if unknown := set(typed.values()) - set(TYPES):
        raise ConfigError(f"{name}: {', '.join(sorted(unknown))}: the types are {', '.join(TYPES)}")
    return replace(parse_call(name, TYPED.sub(r"{{\1\3}}", value)), typed=typed)


def parse_call(name: str, value: str) -> Target:
    value = VARIABLE.sub(lambda m: "{{" + m[1] + ("" if m[2] is None else f"={m[2].strip()}") + "}}", value)
    if value.startswith("kafka:"):
        return parse_topic(name, value)
    if value.startswith(("http://", "https://")):
        url, *headers = (part.strip() for part in value.split(" | "))
        if not urlsplit(url).hostname or any(":" not in h for h in headers):
            raise ConfigError(f"{name}: expected https://address | Header: value")
        return Target("http", url=url, headers={k.strip(): v.strip() for k, v in (h.split(":", 1) for h in headers)})
    try:
        command = tuple(shlex.split(value))
    except ValueError as error:
        raise ConfigError(f"{name}: {error}") from error
    return Target("command", command=command)


def parse_signal(name: str, value: str, reserved: set[str] = RESERVED) -> Signal:
    """field=path, …"""
    fields = {}
    for part in filter(None, (p.strip() for p in value.split(","))):
        key, _, path = (p.strip() for p in part.partition("="))
        if not re.fullmatch(r"\w+", key) or key in reserved:
            raise ConfigError(f"{name}: '{key}' cannot be a field name")
        fields[key] = path or key
    return Signal(fields)


def declared(prefix: str) -> dict[str, tuple[str, str]]:
    """{slug: (variable, value)}. TISSERIN_AGENT_CODE_REVIEW -> code-review."""
    found = {}
    for name, value in sorted(VALUES.get().items()):
        if name.startswith(prefix):
            slug = name.removeprefix(prefix).lower().replace("__", ".").replace("_", "-")
            if not all(map(SLUG.fullmatch, slug.split("."))) or slug.count(".") > ("AGENT" not in prefix):
                raise ConfigError(f"{name}: use letters, digits and _")
            found[slug] = name, value.strip()
    return found


def dotted(slug: str, variable: str) -> str:
    """github-new-issue -> github.new-issue: the application, then what it does. A name of several words ends with __."""
    if "." in slug:
        return slug
    app, _, rest = slug.partition("-")
    if not rest:
        raise ConfigError(f"{variable}: expected two parts, such as {variable}_SOMETHING")
    return f"{app}.{rest}"


def title(slug: str, name: str = "") -> str:
    """The name shown: that of TISSERIN_NAMES, or the slug with a capital."""
    if known := NAMES.get(name or slug):
        return known
    text = slug.replace("-", " ").replace("_", " ")
    return text[:1].upper() + text[1:]


def only(found: object, allowed: set[str], where: str) -> dict:
    if not isinstance(found, dict):
        raise ValueError(f"{where}: expected {', '.join(sorted(allowed))}")
    if unknown := {str(key) for key in found} - allowed:
        raise ValueError(f"{where}: unknown {', '.join(sorted(unknown))}")
    return found


def parse_setting(name: str, found: object) -> Setting:
    found = only({} if found is None else found, {"label", "type", "choices", "default", "optional", "empty"}, name)
    kind, choices = found.get("type", "text"), found.get("choices") or {}
    if isinstance(choices, list):
        choices = {str(choice): str(choice) for choice in choices}
    if not re.fullmatch(r"[A-Za-z]\w{0,39}", name) or name in GIVEN | RESERVED:
        raise ValueError(f"{name}: cannot be the name of a field")
    if kind not in (*TYPES, "choice", "checkboxes") or not isinstance(choices, dict) or bool(choices) != (kind not in TYPES):
        raise ValueError(f"{name}: type is text or datetime, or choice or checkboxes with choices")
    if any("," in str(choice) for choice in choices):
        raise ValueError(f"{name}: no comma in a choice")
    if "empty" in found and (found["empty"] != "first line" or kind != "text"):
        raise ValueError(f"{name}: empty can only be: first line")
    default = found.get("default", "" if found.get("optional") or "empty" in found else None)
    default = ",".join(map(str, default)) if isinstance(default, list) else default if default is None else str(default)
    setting = Setting(str(found.get("label") or name.replace("_", " ").capitalize()), kind, {str(k): str(v) for k, v in choices.items()}, default, "empty" in found)
    if default and not fits(setting, default):
        raise ValueError(f"{name}: {default} is not one of its choices" if choices else f"{name}: {default} is not a date and time")
    return setting


def is_moment(text: str) -> bool:
    """A date, with its time or for the whole day: 2026-12-28T09:00, 2026-12-28T09:00:00+01:00, 2026-12-28."""
    try:
        return bool(re.match(r"\d{4}-\d\d-\d\d", text) and datetime.fromisoformat(text))
    except ValueError:
        return False


def fits(setting: Setting, value: str) -> bool:
    if setting.type in TYPES:
        return setting.type == "text" or not value or bool(VARIABLE.search(value)) or is_moment(value)
    return not value or set(value.split(",") if setting.type == "checkboxes" else [value]) <= set(setting.choices)


def parse_plugin(slug: str, text: str) -> Target:
    """An action described in a file. ValueError when it cannot work. ${NAME} is TISSERIN_PLUGIN_<FILE>_NAME: a plug-in reads no other variable."""
    prefix = f"TISSERIN_PLUGIN_{slug.upper().replace('-', '_')}_"

    def secret(match: re.Match) -> str:
        if not (value := env(prefix + match[1])):
            raise ValueError(f"{prefix}{match[1]} is not set")
        return value

    def filled(found: object) -> object:
        if isinstance(found, dict):
            return {str(key): filled(value) for key, value in found.items()}
        return [filled(value) for value in found] if isinstance(found, list) else re.sub(r"\$\{(\w+)\}", secret, found) if isinstance(found, str) else found
    try:
        found = only(yaml.safe_load(text), {"name", "icon", "fields", "call", "output"}, "the file")
    except yaml.YAMLError as error:
        raise ValueError(" ".join(str(error).split())) from error
    fields = found.get("fields") or {}
    if not isinstance(found.get("name"), str) or not isinstance(fields, dict):
        raise ValueError("expected a name, fields and a call")
    form = {str(name): parse_setting(str(name), given) for name, given in fields.items()}
    if (icon := found.get("icon", "action")) not in ICONS:
        raise ValueError(f"icon: one of {', '.join(ICONS)}")
    if len(form) > 20 or sum(setting.first_line for setting in form.values()) > 1:
        raise ValueError("20 fields at most, and a single one that takes the first line")
    if found.get("output", "answer") not in ("answer", "text"):
        raise ValueError("output is answer or text")
    call = only(found.get("call"), {"url", "method", "headers", "json", "command", "env"}, "call")
    known = {"title": found["name"].strip(), "icon": icon, "form": form, "passes": found.get("output") == "text"}
    if used := {m[1] for m in VARIABLE.finditer(str([call.get(k) for k in ("url", "json", "command")]))} - set(form) - GIVEN:
        raise ValueError(f"{', '.join(sorted(used))}: not in fields")
    if any(VARIABLE.search(str(call.get(name))) for name in ("headers", "env")):
        raise ValueError("no {{name}} in headers or env")
    if ("url" in call) == ("command" in call) or "command" in call and set(call) - {"command", "env"} or "url" in call and "env" in call:
        raise ValueError("call is a url, with method, headers and json, or a command, with env")
    if "command" in call:
        command = call["command"] if isinstance(call["command"], list) else shlex.split(str(call["command"]))
        if not command or "${" in str(command):
            raise ValueError("command: put secrets in env")
        return Target("command", command=tuple(map(str, command)), env={k: str(v) for k, v in filled(call.get("env") or {}).items()}, **known)
    url, headers, method = filled(str(call["url"])), filled(call.get("headers") or {}), str(call.get("method", "POST")).upper()
    if not url.startswith(("http://", "https://")) or not urlsplit(url).hostname or "{{" in urlsplit(url).netloc:
        raise ValueError("url: expected https://address")
    if method not in ("POST", "PUT", "PATCH") or not isinstance(headers, dict):
        raise ValueError("method is POST, PUT or PATCH; headers are {name: value}")
    return Target("http", url=url, method=method, headers={k: str(v) for k, v in headers.items()}, body=filled(call.get("json")), **known)


def read_plugins(folder: Path) -> tuple[dict[str, Target], list[dict[str, str]]]:
    """The plug-ins, and what is wrong with the others: one that is badly written stops nothing."""
    found, problems = {}, []
    for file in sorted([*folder.glob("*.yaml"), *folder.glob("*.yml")]) if folder.is_dir() else []:
        try:
            if not SLUG.fullmatch(file.stem):
                raise ValueError("the name of the file takes a-z, 0-9 and -")
            found[f"plugin.{file.stem}"] = parse_plugin(file.stem, file.read_text("utf-8"))
        except (ValueError, OSError, RecursionError) as error:
            problems.append({"file": file.name, "text": str(error)})
    return found, problems


def build(values: Mapping[str, str]) -> dict[str, object]:
    """All that follows from these values. ConfigError when one is wrong: nothing has changed then."""
    token = VALUES.set(values)
    try:
        return {name: found for name, found in read().items() if name.isupper()}
    finally:
        VALUES.reset(token)


def load(values: Mapping[str, str]) -> None:
    globals().update(build(values))
    i18n.write(DATA_LANG)


def read() -> dict[str, object]:
    KAFKA = env("KAFKA_BOOTSTRAP")
    KAFKA_PREFIX = env("KAFKA_PREFIX", "tisserin.")
    KAFKA_SIGNALS = env("KAFKA_SIGNALS", f"{KAFKA_PREFIX}signals.")
    NAMES = {"github": "GitHub", "gitlab": "GitLab"} | {
        key.strip(): text.strip() for key, _, text in (part.partition("=") for part in env("TISSERIN_NAMES").split(",")) if text.strip()}
    AGENTS = {slug: parse_target(name, value) for slug, (name, value) in declared("TISSERIN_AGENT_").items() if value}
    ACTIONS = {dotted(slug, name): parse_target(name, value) for slug, (name, value) in declared("TISSERIN_ACTION_").items() if value}
    SIGNALS = {dotted(slug, name): parse_signal(name, value, RESERVED - {"labels"} if dotted(slug, name) == ALERT else RESERVED)
               for slug, (name, value) in declared("TISSERIN_SIGNAL_").items()}
    if ALERT in SIGNALS and (missing := {"status", "rule", "title", "folder"} - set(SIGNALS[ALERT].fields)):
        raise ConfigError(f"TISSERIN_SIGNAL_GRAFANA_ALERT: missing {', '.join(sorted(missing))}")
    CALENDARS = {slug: parse_target(name, value) for slug, (name, value) in declared("TISSERIN_CALENDAR_").items() if value}
    for slug, target in CALENDARS.items():
        if target.kind != "http" or "." in slug:
            raise ConfigError(f"TISSERIN_CALENDAR_{slug.upper().replace('-', '_')}: expected https://address | Header: value")
    # What is added to the requests of the HTTP nodes sent there. The workers lock it in the database at their first start (vault.py).
    HTTP = {slug: parse_target(name, value) for slug, (name, value) in declared("TISSERIN_HTTP_").items() if value}
    for slug, target in HTTP.items():
        if target.kind != "http" or not target.headers or "{{" in target.url:
            raise ConfigError(f"TISSERIN_HTTP_{slug.upper().replace('.', '__').replace('-', '_')}: expected https://address | Header: value")
    DATABASES = {slug: parse_database(name, value) for slug, (name, value) in declared("TISSERIN_DATABASE_").items() if value}
    if wrong := next((slug for slug in DATABASES if "." in slug), None):
        raise ConfigError(f"TISSERIN_DATABASE_{wrong.upper().replace('.', '__').replace('-', '_')}: a single _ between words")
    # Topics where tools announce their end: {topic: {field: template}}, besides the usual one.
    ANSWERS = {target.topic: target.fields for target in (parse_topic(name, value) for name, value in declared("TISSERIN_ANSWER_").values())}

    GRAFANA, GRAFANA_TOKEN = env("GRAFANA_URL").rstrip("/"), env("GRAFANA_TOKEN")
    GRAFANA_FOLDER = env("GRAFANA_FOLDER")  # only the alerts of this folder; empty: all
    GRAFANA_GROUP_BY = env("GRAFANA_GROUP_BY")  # a label that groups the alerts, instead of their folder
    LOKI, LOKI_TOKEN, LOKI_TENANT = env("LOKI_URL").rstrip("/"), env("LOKI_TOKEN"), env("LOKI_TENANT")
    LOKI_LABEL = env("LOKI_LABEL", "container")
    PROMETHEUS, PROMETHEUS_TOKEN = env("PROMETHEUS_URL").rstrip("/"), env("PROMETHEUS_TOKEN")

    TOKEN, PASSWORD = env("TISSERIN_TOKEN"), env("TISSERIN_PASSWORD_HASH")  # the password is chosen in the settings page (access.py)
    WEBHOOK_TOKEN = env("TISSERIN_WEBHOOK_TOKEN") or TOKEN
    PUBLIC_URL = env("TISSERIN_PUBLIC_URL", env("TISSERIN_LOCAL_URL", f"http://localhost:{env('TISSERIN_PORT', '7474')}")).rstrip("/")
    HOSTS = {"localhost", "127.0.0.1", "::1", urlsplit(PUBLIC_URL).hostname or "", *env("TISSERIN_ALLOWED_HOSTS").replace(",", " ").split()}
    OIDC_ISSUER = env("TISSERIN_OIDC_ISSUER").rstrip("/").removesuffix("/.well-known/openid-configuration")
    OIDC_CLIENT_ID, OIDC_CLIENT_SECRET = env("TISSERIN_OIDC_CLIENT_ID"), env("TISSERIN_OIDC_CLIENT_SECRET")
    OIDC_USERS = {u.strip().casefold() for u in env("TISSERIN_OIDC_USERS").split(",") if u.strip()}
    if OIDC_ISSUER:
        for name in ("TISSERIN_OIDC_CLIENT_ID", "TISSERIN_OIDC_CLIENT_SECRET", "TISSERIN_OIDC_USERS", "TISSERIN_PUBLIC_URL"):
            if not env(name):
                raise ConfigError(f"{name}: needed with TISSERIN_OIDC_ISSUER")
    TIMEOUT = number("TISSERIN_TIMEOUT_MINUTES", 60) * 60
    CALENDAR_SECONDS = number("TISSERIN_CALENDARS_SECONDS", 60)
    KEEP_DAYS, RUNS_SHOWN = number("TISSERIN_KEEP_DAYS", 90), 20  # the editor shows the last runs of a workflow: these are always kept
    WORKERS = number("TISSERIN_WORKERS", 4)
    try:
        ZONE = ZoneInfo(env("TISSERIN_TIMEZONE", env("TZ", "UTC")))
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ConfigError(f"TISSERIN_TIMEZONE: {error}") from error

    if GRAFANA:
        ACTIONS = {"grafana.annotate": Target("grafana"), "grafana.silence": Target("grafana"), **ACTIONS}

    ACTIONS["tisserin.retry"] = Target("retry", title="Retry the run", icon="redo", passes=True, form={})

    DATA_LANG = env("TISSERIN_DATA_LANG", env("TISSERIN_LANG", "en")).lower()
    i18n.read("TISSERIN_DATA_LANG", DATA_LANG)  # refused when there is no such language
    SMTP, SMTP_PORT = env("SMTP_HOST"), number("SMTP_PORT", 587)
    SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM = env("SMTP_USERNAME"), env("SMTP_PASSWORD"), env("SMTP_FROM")
    SMTP_ALLOWED = {a.strip().casefold() for a in env("SMTP_ALLOWED").split(",") if a.strip()}  # addresses, or @domains; empty: all
    if SMTP:
        if "@" not in SMTP_FROM:
            raise ConfigError("SMTP_FROM: needed with SMTP_HOST, such as Tisserin <tisserin@example.com>")
        ACTIONS["tisserin.email"] = Target("email", title="Email", icon="mail", passes=True, form={
            "to": Setting("To"), "subject": Setting("Subject", default="", first_line=True)})
    PLUGINS, PLUGIN_PROBLEMS = read_plugins(Path(env("TISSERIN_PLUGINS", "plugins")))
    ACTIONS |= PLUGINS
    return locals()


load(os.environ)


def settings(action: str) -> dict[str, str | None]:
    target = ACTIONS[action]
    return {"hours": "24"} if target.kind == "grafana" and action == "grafana.silence" else target.settings
