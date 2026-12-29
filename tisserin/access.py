"""Who may come in: people, with a password or the accounts of a company, and tools, with a token each. Changed in Settings, Access."""
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from . import config, db, settings, sso, vault
from .i18n import t
from .settings import Refused

log = logging.getLogger("tisserin")
SHORTEST = 10  # characters of a password
SETUP = bool(os.environ.get("TISSERIN_KEYS", "").strip())  # installed with docker-compose.yml: a password is chosen on the first visit
CHECKING = threading.Semaphore(4)  # a password takes 16 MB to check


def same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode(), expected.encode())


# --- people -----------------------------------------------------------------------------

def stretched(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def hashed(password: str) -> str:
    if len(password) < SHORTEST:
        raise Refused(t("At least {n} characters.", n=SHORTEST))
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${stretched(password, salt)}"


def opens(given: str) -> str:
    """The session that a password, or the token, opens; "" when it is wrong, after a while."""
    with CHECKING:
        if config.TOKEN and same(given.strip(), config.TOKEN):
            return session(config.TOKEN)
        if config.PASSWORD:
            salt, _, expected = config.PASSWORD.partition("$")
            if same(stretched(given, bytes.fromhex(salt)), expected):
                return session(config.PASSWORD)
        time.sleep(1)
    return ""


def session(of: str) -> str:
    """What the browser shows afterwards: it no longer opens anything once the password has changed."""
    return hmac.new(of.encode(), b"session", hashlib.sha256).hexdigest()


def is_open(cookie: str) -> bool:
    return any(known and same(cookie, session(known)) for known in (config.TOKEN, config.PASSWORD))


def is_closed() -> bool:
    """Does one have to sign in?"""
    return bool(config.TOKEN or config.PASSWORD or config.OIDC_ISSUER)


def is_new() -> bool:
    """A new installation: nobody comes in before a password is chosen."""
    return SETUP and bool(settings.CIPHER) and not is_closed()


def setup_code() -> str:
    """Shown in the log, the same for every web: a stranger who opens a new installation first does not have it."""
    code = base64.b32encode(hmac.new(settings.KEY.encode(), b"setup", hashlib.sha256).digest()).decode()[:12]
    return "-".join(code[i:i + 4] for i in (0, 4, 8))


def set_up(code: str, password: str) -> None:
    given = re.sub(r"[^A-Z0-9]", "", code.upper())
    with CHECKING:
        if not same(given, setup_code().replace("-", "")):
            time.sleep(1)
            raise Refused(t("Wrong code: it is in the log of the web service."))
    choose(password, "")


def choose(password: str, author: str) -> None:
    settings.save({"TISSERIN_PASSWORD_HASH": hashed(password)}, author)


# --- the accounts of a company ------------------------------------------------------------

def accounts(given: dict) -> dict[str, str | None]:
    """The settings to save. secret: None keeps the one it has, for the same service."""
    if not (config.TOKEN or config.PASSWORD):
        raise Refused(t("Choose a password first: it opens Tisserin when the accounts do not."))
    now = settings.everything()
    if not now.get("TISSERIN_PUBLIC_URL", "").strip():
        raise Refused(t("Set the public address first: people come back to it."))
    found = {"TISSERIN_OIDC_ISSUER": given["issuer"], "TISSERIN_OIDC_CLIENT_ID": given["client"], "TISSERIN_OIDC_USERS": given["users"]}
    found = {name: value.strip() for name, value in found.items()}
    if not is_address(found["TISSERIN_OIDC_ISSUER"]):
        raise Refused(t("Expected an address: https://…"))
    if any(not value or not value.isprintable() for value in found.values()):
        raise Refused(t("Every field is needed."))
    secret = given["secret"]
    if secret is None:
        if settings.place(found["TISSERIN_OIDC_ISSUER"]) != settings.place(now.get("TISSERIN_OIDC_ISSUER", "")):
            raise Refused(t("The address changed: type {name} again.", name=t("Client secret")))
        secret = now.get("TISSERIN_OIDC_CLIENT_SECRET", "")
    if not secret.strip() or not secret.isprintable():
        raise Refused(t("Every field is needed."))
    return {**found, "TISSERIN_OIDC_CLIENT_SECRET": secret.strip()}


def try_accounts(changes: dict[str, str | None]) -> None:
    found = settings.build({**settings.everything(), **changes})
    sso.probe(found["OIDC_ISSUER"], found["OIDC_CLIENT_ID"], found["OIDC_CLIENT_SECRET"], f"{found['PUBLIC_URL']}{sso.BACK}")


def no_accounts() -> dict[str, str | None]:
    if not (config.TOKEN or config.PASSWORD):
        raise Refused(t("Choose a password first: it opens Tisserin when the accounts do not."))
    return dict.fromkeys(settings.ACCOUNTS)


def is_address(text: str) -> bool:
    try:
        parts = urlsplit(text)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc and not parts.query and not parts.fragment \
            and (parts.port is None or parts.port > 0) and not re.search(r"[\s\x00-\x1f]", text)
    except ValueError:
        return False


def address(text: str) -> dict[str, str | None]:
    if not is_address(text := text.strip().rstrip("/")):
        raise Refused(t("Expected an address: https://…"))
    return {"TISSERIN_PUBLIC_URL": text}


# --- tools --------------------------------------------------------------------------------

def noted(conn, kind: str, name: str, there: bool, author: str) -> None:
    """For the history: that it changed, not what it holds."""
    conn.execute("INSERT INTO changes (kind, name, content, author) VALUES (%s, %s, %s, %s)", (kind, name, "" if there else None, author))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(name: str, author: str) -> str:
    """Said once: only its digest is kept."""
    name = name.strip()
    if not name or not name.isprintable():
        raise Refused(t("A name is needed."))
    token = f"tis_{secrets.token_urlsafe(32)}"
    with db.pool.connection() as conn:
        if not conn.execute("INSERT INTO tokens (name, digest, hint) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING id", (name, digest(token), token[-4:])).fetchone():
            raise Refused(t("This name is taken."))
        noted(conn, "token", name, True, author)
    return token


def revoke(token_id: int, author: str) -> bool:
    with db.pool.connection() as conn:
        found = conn.execute("DELETE FROM tokens WHERE id = %s RETURNING name", (token_id,)).fetchone()
        if found:
            noted(conn, "token", found["name"], False, author)
    return bool(found)


def is_tool(given: str) -> bool:
    if config.WEBHOOK_TOKEN and same(given, config.WEBHOOK_TOKEN):
        return True
    if not given.startswith("tis_"):
        return False
    found = db.one("SELECT id, used_at IS NULL OR used_at < now() - interval '1 minute' AS old FROM tokens WHERE digest = %s", digest(given))
    if found and found["old"]:
        db.query("UPDATE tokens SET used_at = now() WHERE id = %s", found["id"])
    return bool(found)


# --- secrets ------------------------------------------------------------------------------

def save_secret(slug: str, given: dict, author: str) -> None:
    name, url, header, value = given["name"].strip(), given["url"].strip(), given["header"].strip(), given["value"]
    if not config.SLUG.fullmatch(slug) or not name or not name.isprintable():
        raise Refused(t("A name is needed."))
    if not is_address(url):
        raise Refused(t("Expected an address: https://…"))
    with db.pool.connection() as conn:
        conn.execute(vault.LOCK)
        if not (now := vault.lock(conn)):
            raise Refused(t("No worker can keep a secret yet."))
        old = conn.execute("SELECT * FROM secrets WHERE slug = %s AND sealed IS NOT NULL", (slug,)).fetchone()
        if bool(old) == given["new"]:
            raise Refused(t("This name is taken.") if old else t("no longer configured"))
        if value is None:  # locked with its address and its header: neither can change without it
            if not old or (url, header) != (old["url"], old["headers"]) or old["lock"] != now:
                raise Refused(t("Type {name} again.", name=t("Value")))
            conn.execute("UPDATE secrets SET name = %s WHERE slug = %s", (name, slug))
        else:
            value = value.strip()
            if not re.fullmatch(r"[A-Za-z0-9-]+", header) or not value or not value.isascii() or not value.isprintable():
                raise Refused(t("{name}: a header has a name and a value.", name=header or "?"))
            vault.write(conn, now, slug, name, url, {header: value})
        noted(conn, "secret", name, True, author)


def remove_secret(slug: str, author: str) -> bool:
    """Its place stays: the environment does not bring it back."""
    with db.pool.connection() as conn:
        found = conn.execute("UPDATE secrets SET sealed = NULL WHERE slug = %s AND sealed IS NOT NULL RETURNING name", (slug,)).fetchone()
        if found:
            noted(conn, "secret", found["name"], False, author)
    return bool(found)


def shown() -> dict:
    """For the page: never a value."""
    values, (can_keep, kept) = settings.everything(), vault.listed()
    graphs = db.query("SELECT name, graph FROM workflows WHERE deleted_at IS NULL ORDER BY name")
    asked = {(row["name"], url) for row in graphs for node in row["graph"]["nodes"] if node["type"] == "http" and (url := (node.get("params") or {}).get("url"))}
    return {"password": bool(config.PASSWORD), "token": bool(config.TOKEN), "address": config.PUBLIC_URL, "addressSet": bool(values.get("TISSERIN_PUBLIC_URL", "").strip()),
            "accounts": {"issuer": config.OIDC_ISSUER, "client": config.OIDC_CLIENT_ID, "users": values.get("TISSERIN_OIDC_USERS", "").strip() if config.OIDC_ISSUER else "",
                         "hasSecret": bool(config.OIDC_CLIENT_SECRET), "back": f"{config.PUBLIC_URL}{sso.BACK}"},
            "tokens": db.query("SELECT id, name, hint, used_at FROM tokens ORDER BY lower(name)"), "sharedToken": bool(config.WEBHOOK_TOKEN), "canKeep": can_keep,
            "secrets": [{**s, "used": sorted({name for name, url in asked if vault.is_under(s["url"], url)})} for s in kept]}
