"""Everything that is yours comes from the environment: agents, actions, signals, monitoring, access. See .env.example."""
import os
import re
import shlex
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VARIABLE = re.compile(r"\{\{\s*([\w.-]+)\s*(?:=([^{}]*))?\}\}")  # {{name}}, or {{name=default}}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
RESERVED = {"at", "labels"}
GIVEN = {"id", "at", "text", "agent", "action"}  # known without being set
ALERT = "grafana.alert"


class ConfigError(SystemExit):
    pass


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def number(name: str, default: int) -> int:
    value = env(name, str(default))
    if not value.isdigit() or int(value) < 1:
        raise ConfigError(f"{name}={value}: a whole number above 0 is expected")
    return int(value)


@dataclass(frozen=True)
class Target:
    """Where an agent or an action runs: a command, an address, or a Kafka topic."""
    kind: str
    command: tuple[str, ...] = ()
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    topic: str = ""
    fields: dict[str, str] = field(default_factory=dict)  # kafka: what to send, when it is not the usual JSON

    @property
    def settings(self) -> dict[str, str | None]:
        """The {{names}} it uses, set in the node or taken from what started the workflow, with their default."""
        found: dict[str, str | None] = {}
        for match in VARIABLE.finditer(" ".join((*self.command, self.url, *self.fields.values()))):
            if match[1] not in GIVEN and found.get(match[1]) is None:
                found[match[1]] = match[2]
        return found


@dataclass(frozen=True)
class Signal:
    """What an application may announce. fields: {name: path in the JSON it sends}; topic: the Kafka topic to read, when it is its own."""
    fields: dict[str, str]
    topic: str = ""


def parse_topic(name: str, value: str) -> Target:
    """kafka:<topic>, then what its messages hold: kafka:<topic> | field=text with {{names}}, field=…"""
    if not KAFKA:
        raise ConfigError(f"{name}: set KAFKA_BOOTSTRAP to use a Kafka topic")
    topic, _, fields = (part.strip() for part in value.removeprefix("kafka:").partition(" | "))
    parts = [part.partition("=") for part in re.split(r",\s*(?=\w+=)", fields) if part]
    if not topic or any(not re.fullmatch(r"\w+", key.strip()) or not equal for key, equal, _ in parts):
        raise ConfigError(f"{name}: expected kafka:topic | field={{{{text}}}}, field=…")
    return Target("kafka", topic=topic, fields={key.strip(): text.strip() for key, _, text in parts})


def parse_target(name: str, value: str) -> Target:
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
    """field=path, …, after kafka:<topic> | when it comes from a topic that exists already."""
    fields, topic = {}, ""
    if value.startswith("kafka:"):
        if not KAFKA:
            raise ConfigError(f"{name}: set KAFKA_BOOTSTRAP to use a Kafka topic")
        topic, _, value = (part.strip() for part in value.removeprefix("kafka:").partition("|"))
        if not re.fullmatch(r"[\w.-]+", topic):
            raise ConfigError(f"{name}: expected kafka:topic | field=path, field=…")
    for part in filter(None, (p.strip() for p in value.split(","))):
        key, _, path = (p.strip() for p in part.partition("="))
        if not re.fullmatch(r"\w+", key) or key in reserved:
            raise ConfigError(f"{name}: '{key}' cannot be a field name")
        fields[key] = path or key
    return Signal(fields, topic)


def declared(prefix: str) -> dict[str, tuple[str, str]]:
    """{slug: (variable, value)}. TISSERIN_AGENT_CODE_REVIEW -> code-review."""
    found = {}
    for name, value in sorted(os.environ.items()):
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
# Topics where tools announce their end: {topic: {field: template}}, besides the usual one.
ANSWERS = {target.topic: target.fields for target in (parse_topic(name, value) for name, value in declared("TISSERIN_ANSWER_").values())}

GRAFANA, GRAFANA_TOKEN = env("GRAFANA_URL").rstrip("/"), env("GRAFANA_TOKEN")
GRAFANA_FOLDER = env("GRAFANA_FOLDER")  # only the alerts of this folder; empty: all
GRAFANA_GROUP_BY = env("GRAFANA_GROUP_BY")  # a label that groups the alerts, instead of their folder
LOKI, LOKI_TOKEN, LOKI_TENANT = env("LOKI_URL").rstrip("/"), env("LOKI_TOKEN"), env("LOKI_TENANT")
LOKI_LABEL = env("LOKI_LABEL", "container")
PROMETHEUS, PROMETHEUS_TOKEN = env("PROMETHEUS_URL").rstrip("/"), env("PROMETHEUS_TOKEN")

TOKEN = env("TISSERIN_TOKEN")
WEBHOOK_TOKEN = env("TISSERIN_WEBHOOK_TOKEN") or TOKEN
PUBLIC_URL = env("TISSERIN_PUBLIC_URL", f"http://localhost:{env('TISSERIN_PORT', '7474')}").rstrip("/")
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
WORKERS = number("TISSERIN_WORKERS", 4)
URGENT = {s.strip().lower() for s in env("TISSERIN_URGENT", "critical").split(",")}
try:
    ZONE = ZoneInfo(env("TISSERIN_TIMEZONE", env("TZ", "UTC")))
except (ZoneInfoNotFoundError, ValueError) as error:
    raise ConfigError(f"TISSERIN_TIMEZONE: {error}") from error

if GRAFANA:
    ACTIONS = {"grafana.annotate": Target("grafana"), "grafana.silence": Target("grafana"), **ACTIONS}


def settings(action: str) -> dict[str, str | None]:
    target = ACTIONS[action]
    return {"hours": "24"} if target.kind == "grafana" and action == "grafana.silence" else target.settings
