"""Everything that is yours comes from the environment: agents, actions, signals, monitoring, access. See .env.example."""
import os
import re
import shlex
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VARIABLE = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
RESERVED = {"at", "labels"}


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

    @property
    def settings(self) -> list[str]:
        """The {{names}} it uses, set in the node or taken from what started the workflow."""
        found = VARIABLE.findall(" ".join((*self.command, self.url)))
        return [name for name in dict.fromkeys(found) if name != "text"]


@dataclass(frozen=True)
class Signal:
    """What an application may announce. fields: {name: path in the JSON it sends}."""
    fields: dict[str, str]


def parse_target(name: str, value: str) -> Target:
    if value.startswith("kafka:"):
        if not KAFKA:
            raise ConfigError(f"{name}: set KAFKA_BOOTSTRAP to use a Kafka topic")
        return Target("kafka", topic=value.removeprefix("kafka:").strip())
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


def parse_signal(name: str, value: str) -> Signal:
    fields = {}
    for part in filter(None, (p.strip() for p in value.split(","))):
        key, _, path = (p.strip() for p in part.partition("="))
        if not re.fullmatch(r"\w+", key) or key in RESERVED:
            raise ConfigError(f"{name}: '{key}' cannot be a field name")
        fields[key] = path or key
    return Signal(fields)


def declared(prefix: str) -> dict[str, tuple[str, str]]:
    """{slug: (variable, value)}. TISSERIN_AGENT_CODE_REVIEW -> code-review."""
    found = {}
    for name, value in sorted(os.environ.items()):
        if name.startswith(prefix):
            slug = name.removeprefix(prefix).lower().replace("_", "-")
            if not SLUG.fullmatch(slug):
                raise ConfigError(f"{name}: use letters, digits and _")
            found[slug] = name, value.strip()
    return found


def dotted(slug: str, variable: str) -> str:
    """github-new-issue -> github.new-issue: the application, then what it does."""
    app, _, rest = slug.partition("-")
    if not rest:
        raise ConfigError(f"{variable}: expected two parts, such as {variable}_SOMETHING")
    return f"{app}.{rest}"


def title(slug: str) -> str:
    text = slug.replace("-", " ").replace("_", " ")
    return text[:1].upper() + text[1:]


KAFKA = env("KAFKA_BOOTSTRAP")
KAFKA_PREFIX = env("KAFKA_PREFIX", "tisserin.")
AGENTS = {slug: parse_target(name, value) for slug, (name, value) in declared("TISSERIN_AGENT_").items() if value}
ACTIONS = {dotted(slug, name): parse_target(name, value) for slug, (name, value) in declared("TISSERIN_ACTION_").items() if value}
SIGNALS = {dotted(slug, name): parse_signal(name, value) for slug, (name, value) in declared("TISSERIN_SIGNAL_").items()}

GRAFANA, GRAFANA_TOKEN = env("GRAFANA_URL").rstrip("/"), env("GRAFANA_TOKEN")
GRAFANA_FOLDER = env("GRAFANA_FOLDER")  # only the alerts of this folder; empty: all
LOKI, LOKI_TOKEN, LOKI_TENANT = env("LOKI_URL").rstrip("/"), env("LOKI_TOKEN"), env("LOKI_TENANT")
LOKI_LABEL = env("LOKI_LABEL", "container")
PROMETHEUS, PROMETHEUS_TOKEN = env("PROMETHEUS_URL").rstrip("/"), env("PROMETHEUS_TOKEN")

TOKEN = env("TISSERIN_TOKEN")
WEBHOOK_TOKEN = env("TISSERIN_WEBHOOK_TOKEN") or TOKEN
PUBLIC_URL = env("TISSERIN_PUBLIC_URL", f"http://localhost:{env('TISSERIN_PORT', '7474')}").rstrip("/")
HOSTS = {"localhost", "127.0.0.1", "::1", urlsplit(PUBLIC_URL).hostname or "", *env("TISSERIN_ALLOWED_HOSTS").replace(",", " ").split()}
TIMEOUT = number("TISSERIN_TIMEOUT_MINUTES", 60) * 60
WORKERS = number("TISSERIN_WORKERS", 4)
URGENT = {s.strip().lower() for s in env("TISSERIN_URGENT", "critical").split(",")}
try:
    ZONE = ZoneInfo(env("TISSERIN_TIMEZONE", env("TZ", "UTC")))
except (ZoneInfoNotFoundError, ValueError) as error:
    raise ConfigError(f"TISSERIN_TIMEZONE: {error}") from error

if GRAFANA:
    if clash := {"grafana.silence", "grafana.annotate"} & set(ACTIONS):
        raise ConfigError(f"{', '.join(clash)}: already provided when GRAFANA_URL is set")
    ACTIONS |= {"grafana.annotate": Target("grafana"), "grafana.silence": Target("grafana")}


def settings(action: str) -> list[str]:
    return ["hours"] if action == "grafana.silence" else ACTIONS[action].settings
