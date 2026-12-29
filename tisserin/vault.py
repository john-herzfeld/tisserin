"""The secrets of the HTTP nodes. Anyone may lock one, with the public key; only the workers hold the key that opens them.

The address and the header are locked with the value: whoever changes the database cannot send it elsewhere."""
import base64
import json
import logging
from urllib.parse import unquote, urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import config, db
from .i18n import t

log = logging.getLogger("tisserin.vault")
LOCK = "SELECT pg_advisory_xact_lock(7477)"
PORTS = {"http": 80, "https": 443}
ONCE = bytes(12)  # each key is used for a single message


def encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def opener(key: str) -> X25519PrivateKey:
    digest = hashes.Hash(hashes.SHA256())
    digest.update(key.encode())
    return X25519PrivateKey.from_private_bytes(digest.finalize())


def lock_of(private: X25519PrivateKey) -> str:
    return encode(private.public_key().public_bytes_raw())


def derived(shared: bytes, sender: bytes, receiver: bytes) -> ChaCha20Poly1305:
    return ChaCha20Poly1305(HKDF(hashes.SHA256(), 32, None, b"tisserin secret" + sender + receiver).derive(shared))


def seal(lock: str, content: dict) -> str:
    receiver, once = base64.b64decode(lock), X25519PrivateKey.generate()
    sender = once.public_key().public_bytes_raw()
    cipher = derived(once.exchange(X25519PublicKey.from_public_bytes(receiver)), sender, receiver)
    return encode(sender + cipher.encrypt(ONCE, json.dumps(content).encode(), None))


def unseal(private: X25519PrivateKey, sealed: str) -> dict:
    raw = base64.b64decode(sealed)
    cipher = derived(private.exchange(X25519PublicKey.from_public_bytes(raw[:32])), raw[:32], private.public_key().public_bytes_raw())
    return json.loads(cipher.decrypt(ONCE, raw[32:], None))


def is_under(known: str, url: str) -> bool:
    """Is this address the one of a secret, or under it?"""
    try:
        a, b = urlsplit(known), urlsplit(url)
        places = [(p.scheme.lower(), (p.hostname or "").lower(), p.port or PORTS.get(p.scheme.lower())) for p in (a, b)]
    except ValueError:
        return False
    path, under = unquote(b.path), unquote(a.path).rstrip("/")
    parts = path.split("/")
    return places[0] == places[1] and "@" not in b.netloc and ".." not in parts and "." not in parts and (path == under or path.startswith(under + "/"))


# --- for the web ------------------------------------------------------------------------

def lock(conn) -> str:
    """The public key of the workers; "" when none has started yet, or they keep no key."""
    found = conn.execute("SELECT public FROM vault").fetchone()
    return found["public"] if found else ""


def listed() -> tuple[bool, list[dict]]:
    """Can secrets be saved? And those there are, without their values. lost: locked for workers whose key is gone."""
    with db.pool.connection() as conn:
        now = lock(conn)
        rows = conn.execute("SELECT slug, name, url, headers, lock FROM secrets WHERE sealed IS NOT NULL ORDER BY lower(name)").fetchall()
    return bool(now), [{"slug": r["slug"], "name": r["name"], "url": r["url"], "header": r["headers"], "lost": r["lock"] != now} for r in rows]


def write(conn, now: str, slug: str, name: str, url: str, headers: dict[str, str]) -> None:
    conn.execute("""INSERT INTO secrets (slug, name, url, headers, lock, sealed) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (slug) DO UPDATE
                    SET name = EXCLUDED.name, url = EXCLUDED.url, headers = EXCLUDED.headers, lock = EXCLUDED.lock, sealed = EXCLUDED.sealed""",
                 (slug, name, url, ", ".join(headers), now, seal(now, {"url": url, "headers": headers})))


# --- for the workers --------------------------------------------------------------------

class Vault:
    """What a worker can open. Without a key, it only knows its environment."""

    def __init__(self, key: str) -> None:
        self.private = opener(key) if key else None

    def begin(self) -> None:
        """Gives the public key. What the environment holds and the database has never seen is locked in it; then the database decides."""
        if not self.private:
            return
        mine = lock_of(self.private)
        with db.pool.connection() as conn:
            conn.execute(LOCK)
            if (before := lock(conn)) != mine:
                conn.execute("INSERT INTO vault (public) VALUES (%s) ON CONFLICT (one) DO UPDATE SET public = EXCLUDED.public", (mine,))
                if before:
                    log.warning("the key of the workers changed: the secrets have to be typed again. All the workers need the same key.")
            known = {r["slug"]: r for r in conn.execute("SELECT slug, lock, sealed FROM secrets").fetchall()}
            for slug, target in config.HTTP.items():
                if slug not in known or known[slug]["sealed"] and known[slug]["lock"] != mine:
                    write(conn, mine, slug, config.title(slug), target.url, target.headers)
        if other := sorted(slug for slug in config.HTTP if slug in known and known[slug]["lock"] == mine):
            log.info("the settings page decides, not the environment, for the secrets: %s", ", ".join(other))

    def headers(self, url: str) -> dict[str, str]:
        """What to add to a request to this address."""
        found: dict[str, str] = {}
        for place, headers in sorted(self.known(url), key=lambda known: len(known[0])):
            if is_under(place, url):
                found |= headers
        return found

    def known(self, url: str) -> list[tuple[str, dict[str, str]]]:
        if not self.private:
            return [(target.url, target.headers) for target in config.HTTP.values()]
        found = []
        for row in db.query("SELECT name, url, sealed FROM secrets WHERE sealed IS NOT NULL"):
            try:
                content = unseal(self.private, row["sealed"])
                found.append((content["url"], content["headers"]))
            except (InvalidTag, ValueError, KeyError):
                if is_under(row["url"], url):  # better than a request without it
                    raise ValueError(t("{name}: type this secret again in Settings, Access.", name=row["name"]))
        return found
