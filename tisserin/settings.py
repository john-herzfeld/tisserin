"""The settings kept in the database, encrypted: the same names and the same values as in the environment. With a key, what the
environment holds is copied here the first time it is seen; from then on, the settings page decides. Without it, nothing of this exists.

Commands stay in the environment: whoever signs in must not be able to choose what runs on the machine."""
import base64
import hashlib
import logging
import os
import re
import threading
from urllib.parse import quote, urlencode, urlsplit

from cryptography.fernet import Fernet, InvalidToken

from . import config, db, keys
from .i18n import t

log = logging.getLogger("tisserin.settings")
BELL, LOCK = "tisserin_settings", "SELECT pg_advisory_xact_lock(7476)"
KEY = keys.key("TISSERIN_KEY", "TISSERIN_KEYS")
CIPHER = Fernet(base64.urlsafe_b64encode(hashlib.sha256(KEY.encode()).digest())) if KEY else None
TOOLS = {"agents": "TISSERIN_AGENT_", "actions": "TISSERIN_ACTION_", "signals": "TISSERIN_SIGNAL_", "calendars": "TISSERIN_CALENDAR_", "databases": "TISSERIN_DATABASE_"}
# Each service: its address, its other settings, and its secret, which is only kept for the same address.
SERVICES = {"grafana": ("GRAFANA_URL", ("GRAFANA_FOLDER", "GRAFANA_GROUP_BY"), "GRAFANA_TOKEN"),
            "loki": ("LOKI_URL", ("LOKI_TENANT", "LOKI_LABEL"), "LOKI_TOKEN"),
            "prometheus": ("PROMETHEUS_URL", (), "PROMETHEUS_TOKEN"),
            "kafka": ("KAFKA_BOOTSTRAP", ("KAFKA_PREFIX", "KAFKA_SIGNALS"), ""),
            "email": ("SMTP_HOST", ("SMTP_PORT", "SMTP_USERNAME", "SMTP_FROM", "SMTP_ALLOWED"), "SMTP_PASSWORD")}
GENERAL = {"TISSERIN_TIMEZONE": "UTC", "TISSERIN_DATA_LANG": "en", "TISSERIN_TIMEOUT_MINUTES": "60", "TISSERIN_KEEP_DAYS": "90", "TISSERIN_WORKERS": "4", "TISSERIN_CALENDARS_SECONDS": "60"}
NAMES = "TISSERIN_NAMES"
GENERAL[NAMES] = ""
ACCOUNTS = ("TISSERIN_OIDC_ISSUER", "TISSERIN_OIDC_CLIENT_ID", "TISSERIN_OIDC_CLIENT_SECRET", "TISSERIN_OIDC_USERS")
ACCESS = {*ACCOUNTS, "TISSERIN_PUBLIC_URL"}  # and the password, which the environment does not give
PASSWORD = "TISSERIN_PASSWORD_HASH"
SINGLE = {*GENERAL, *(name for address, others, secret in SERVICES.values() for name in (address, *others, secret) if name)}


class Refused(ValueError):
    pass


def is_command(value: str) -> bool:
    return bool(value.strip()) and not value.strip().startswith(("kafka:", "http://", "https://"))


def belongs(name: str, value: str) -> bool:
    """Can this setting be in the database?"""
    if name.startswith((TOOLS["agents"], TOOLS["actions"], TOOLS["calendars"])):
        return not is_command(value)
    return name in SINGLE or name in ACCESS or name.startswith((TOOLS["signals"], TOOLS["databases"]))


def hidden(value: str) -> str:
    return CIPHER.encrypt(value.encode()).decode()


def shown(value: str) -> str:
    try:
        return CIPHER.decrypt(value.encode()).decode()
    except InvalidToken:
        raise config.ConfigError("TISSERIN_KEY: not the one the settings were saved with")


def stored(conn) -> dict[str, str | None]:
    """None: taken away in the settings page, whatever the environment says."""
    return {r["name"]: r["value"] and shown(r["value"]) for r in conn.execute("SELECT name, value FROM settings").fetchall()}


def merged(changes: dict[str, str | None]) -> dict[str, str]:
    return {name: value for name, value in {**os.environ, **changes}.items() if value is not None}


def mark(conn) -> str:
    return conn.execute("SELECT coalesce(md5(string_agg(name || ':' || coalesce(value, '-'), ',' ORDER BY name)), '') AS mark FROM settings").fetchone()["mark"]


def write(conn, name: str, value: str | None, author: str) -> None:
    kept = None if value is None else hidden(value)
    conn.execute("INSERT INTO settings (name, value) VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value", (name, kept))
    conn.execute("INSERT INTO changes (kind, name, content, author) VALUES ('setting', %s, %s, %s)", (name, kept, author))


class Settings:
    """Those in use in this process."""
    mark: str | None = None

    def __init__(self) -> None:
        self.lock = threading.Lock()  # what is read first is taken first

    def begin(self) -> None:
        """What the environment holds and the database has never seen is copied; then the database decides."""
        if not CIPHER:
            return
        with db.pool.connection() as conn:
            conn.execute(LOCK)
            known = stored(conn)
            for name, value in sorted(os.environ.items()):
                is_set = value.strip() or name.startswith(TOOLS["signals"])  # a signal may have no field
                if name not in known and is_set and belongs(name, value):
                    write(conn, name, value.strip(), "")
        if other := sorted(name for name, value in known.items() if name in os.environ and value != os.environ[name].strip()):
            log.info("the settings page decides, not the environment, for: %s", ", ".join(other))
        self.follow()

    def follow(self) -> bool:
        """Takes what was saved since."""
        if not CIPHER:
            return False
        with self.lock:
            with db.pool.connection() as conn:
                if (found := mark(conn)) == self.mark:
                    return False
                values = stored(conn)
            config.load(merged(values))
            self.mark = found
        return True


current = Settings()


class Follower(threading.Thread):
    """Keeps the settings of a process up to date."""

    def __init__(self) -> None:
        super().__init__(name="settings", daemon=True)
        self.bell, self.stopping = db.Bell(BELL), threading.Event()

    def run(self) -> None:
        if not CIPHER:
            return
        self.bell.start()
        while not self.stopping.is_set():
            heard = self.bell.count
            try:
                if current.follow():
                    log.info("settings changed")
            except (Exception, SystemExit) as error:
                log.error("settings not taken: %s", error)
                self.stopping.wait(1)
            self.bell.wait(heard, 5)

    def stop(self) -> None:
        self.stopping.set()
        self.bell.stop()


def save(changes: dict[str, str | None], author: str) -> None:
    """All or nothing. Refused when Tisserin could not start with them."""
    with db.pool.connection() as conn:
        conn.execute(LOCK)
        before = stored(conn)
        build({**before, **changes})
        for name, value in changes.items():
            if name not in before or before[name] != value:
                write(conn, name, value, author)
        conn.execute("SELECT pg_notify(%s, '')", (BELL,))
    current.follow()


def build(values: dict[str, str | None]) -> dict[str, object]:
    try:
        return config.build(merged(values))
    except SystemExit as error:
        raise Refused(str(error)) from error


# --- what the page shows, and what it sends ---------------------------------------------

def everything() -> dict[str, str]:
    if not CIPHER:
        return dict(os.environ)
    with db.pool.connection() as conn:
        return merged(stored(conn))


def declared(kind: str, values: dict[str, str]) -> dict[str, tuple[str, str]]:
    """{slug: (name of the setting, value)}"""
    token = config.VALUES.set(values)
    try:
        found = config.declared(TOOLS[kind])
    finally:
        config.VALUES.reset(token)
    return {config.dotted(slug, name) if kind in ("actions", "signals") else slug: (name, value) for slug, (name, value) in found.items() if value or kind == "signals"}


def cut(value: str) -> dict:
    """An agent, an action or a calendar in parts, without its secrets."""
    if is_command(value):
        return {"by": "command", "command": value.split()[0]}  # the rest may hold a secret
    first, *rest = (part.strip() for part in value.split(" | "))
    if first.startswith("kafka:"):
        return {"by": "kafka", "topic": first.removeprefix("kafka:").strip(), "fields": " | ".join(rest)}
    return {"by": "http", "url": first, "headers": [h.partition(":")[0].strip() for h in rest]}


def cut_database(value: str) -> dict:
    """Without its password."""
    found = config.parse_database("", value)
    return {"by": "database", "type": found.type, "address": found.address, "database": found.name, "user": found.user, "hasPassword": bool(found.password), "write": found.write}


def place(address: str) -> tuple:
    """Whom a secret is for."""
    try:
        parts = urlsplit(address if "://" in address else f"//{address}")
        return parts.scheme, parts.hostname, parts.port
    except ValueError:
        return (address,)


def joined(kind: str, given: dict, before: str = "") -> str:
    """The value of a setting, from its parts. A header without a value keeps the one it had, if the address is on the same server."""
    if kind == "signals":
        return given.get("fields", "").strip()
    if given.get("by") == "kafka" and kind != "calendars":
        fields = given.get("fields", "").strip()
        return f"kafka:{given.get('topic', '').strip()}" + (f" | {fields}" if fields else "")
    url = given.get("url", "").strip()
    if not url.startswith(("http://", "https://")) or " | " in url or "\n" in url:
        raise Refused(t("Expected an address: https://…"))
    old = {} if is_command(before) or before.startswith("kafka:") else {
        h.partition(":")[0].strip().lower(): h.partition(":")[2].strip() for h in before.split(" | ")[1:]}
    parts = [url]
    for header in given.get("headers", []):
        name, value = header["name"].strip(), header.get("value")
        if not name and not value:
            continue
        if value is None:
            if place(url) != place(before.split(" | ")[0].strip()):
                raise Refused(t("The address changed: type {name} again.", name=name))
            value = old.get(name.lower())
        value = (value or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9-]+", name) or not value or " | " in value or not value.isprintable():
            raise Refused(t("{name}: a header has a name and a value.", name=name or "?"))
        parts.append(f"{name}: {value}")
    return " | ".join(parts)


def joined_database(given: dict, before: str) -> str:
    """Without a password, it keeps the one it had, if the server is the same."""
    kind, address, old = given.get("type"), given.get("address", "").strip(), config.parse_database("", before) if before else None
    name, user, password = given.get("database", "").strip(), given.get("user", "").strip(), given.get("password")
    if kind not in config.DATABASE_TYPES or not re.fullmatch(r"([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?", address):
        raise Refused(t("Expected an address: db.example.com:5432"))
    if not name:
        raise Refused(t("Missing: {names}", names=t("Database")))
    same = old and place(old.address) == place(address)
    if password is None:
        if old and old.password and not same:
            raise Refused(t("The address changed: type {name} again.", name=t("Password")))
        password = old.password if old else ""
    account = quote(user, safe="") + (f":{quote(password, safe='')}" if password else "")
    options = f"?{urlencode(old.options)}" if same and old.options else ""
    return f"{kind}://{account}{'@' if account else ''}{address}/{quote(name, safe='')}{options}" + (" | write" if given.get("write") else "")


def named(values: dict[str, str], key: str, name: str | None) -> str:
    """TISSERIN_NAMES, with this one changed or taken away."""
    found = {k.strip(): v.strip() for k, _, v in (part.partition("=") for part in values.get(NAMES, "").split(",")) if v.strip()}
    found.pop(key, None)
    if name:
        if "," in name or "=" in name or not name.isprintable():
            raise Refused(t("No comma and no = in a name."))
        found[key] = name
    return ", ".join(f"{k}={v}" for k, v in found.items())


def tool(kind: str, slug: str, given: dict | None, new: bool = False) -> dict[str, str | None]:
    """The settings to change to save an agent, an action, a signal, a calendar or a database; given: None to take it away."""
    values = everything()
    known = declared(kind, values)
    if (slug in known) == new:
        raise Refused(t("This name is taken.") if new else t("no longer configured"))
    parts = slug.split(".")
    if not all(config.SLUG.fullmatch(p) for p in parts) or len(parts) != (2 if kind in ("actions", "signals") else 1):
        raise Refused(t("Identifier: a-z, 0-9 and -, in two parts such as shop.new-order.") if kind in ("actions", "signals") else t("Identifier: a-z, 0-9 and -."))
    if new and kind == "signals" and parts[0] == config.ALERT.partition(".")[0] and slug != config.ALERT:
        raise Refused(t("Names in grafana. are kept for the Alert trigger: choose another one, such as infra.alert."))
    name, before = known.get(slug) or (TOOLS[kind] + slug.upper().replace(".", "__").replace("-", "_"), "")
    if is_command(before) and kind not in ("signals", "databases"):
        raise Refused(t("Set at deployment."))
    if given is None:
        changes, label = {name: None}, None
    else:
        label = given.get("name", "").strip()
        changes = {name: joined_database(given, before) if kind == "databases" else joined(kind, given, before)}
        if label == config.title(slug.rpartition(".")[2], "\0"):
            label = None
    names = named(values, slug, label)
    return changes if names == named(values, "", None) else {**changes, NAMES: names}


def values_of(given: dict[str, str | None]) -> dict[str, str | None]:
    """The settings of a service, or the general ones. None: a secret that stays as it is."""
    if wrong := set(given) - SINGLE:
        raise Refused(", ".join(sorted(wrong)))
    now, changes = everything(), {name: value.strip() for name, value in given.items() if value is not None}
    if any("\n" in value or "\0" in value for value in changes.values()):
        raise Refused(t("A setting is a single line."))
    for address, _, secret in SERVICES.values():
        moved = place(changes.get(address, now.get(address, ""))) != place(now.get(address, ""))
        if secret and moved and now.get(secret) and secret not in changes:
            if changes[address]:
                raise Refused(t("The address changed: type {name} again.", name=t("Password") if address == "SMTP_HOST" else "Token"))
            changes[secret] = ""
    return changes


def as_it_was(conn, change_id: int) -> dict[str, str | None]:
    """What to save to come back to this change. An address and its secret come back together: a secret never goes to another address."""
    found = conn.execute("SELECT * FROM changes WHERE id = %s AND kind = 'setting' AND name <> %s AND content IS NOT NULL", (change_id, PASSWORD)).fetchone()
    if not found:
        raise LookupError(change_id)
    together = [ACCOUNTS, *((address, secret) for address, _, secret in SERVICES.values() if secret)]
    names = list(next((names for names in together if found["name"] in names), [found["name"]]))
    rows = conn.execute("""SELECT DISTINCT ON (name) name, content FROM changes WHERE kind = 'setting' AND name = ANY(%s) AND created_at <= %s
                           ORDER BY name, id DESC""", (names, found["created_at"])).fetchall()  # what is saved together has the same time
    return {**dict.fromkeys(names, ""), **{r["name"]: r["content"] and shown(r["content"]) for r in rows}}


def label(kind: str, name: str) -> tuple[str, str]:
    """What a setting is about: (kind, what), for the history."""
    if kind in ("schema", "prompt"):
        return f"{kind.capitalize()}s", name
    if kind in ("token", "secret") or name in ACCESS or name == PASSWORD:
        return "Access", name
    for title, prefix in TOOLS.items():
        if name.startswith(prefix):
            slug = name.removeprefix(prefix).lower().replace("__", ".").replace("_", "-")
            return title.capitalize(), slug
    if name in GENERAL:
        return "General", name
    return "Connections", name
