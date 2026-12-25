"""Sign-in with OpenID Connect: authorization code with PKCE. Who the person is comes from the provider's userinfo address."""
import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import quote, urlencode

import httpx

from . import config

CALLBACK = f"{config.PUBLIC_URL}/api/login/callback"
SECONDS = 30 * 86400
ERRORS = (httpx.HTTPError, httpx.InvalidURL, KeyError, ValueError, TypeError, AttributeError)


def provider() -> dict:
    return httpx.get(f"{config.OIDC_ISSUER}/.well-known/openid-configuration", timeout=10, follow_redirects=True).raise_for_status().json()


def begin() -> tuple[str, str]:
    """Where to send the browser, and what it keeps until it comes back."""
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    address = provider()["authorization_endpoint"]
    return f"{address}{'&' if '?' in address else '?'}" + urlencode({
        "response_type": "code", "client_id": config.OIDC_CLIENT_ID, "redirect_uri": CALLBACK, "scope": "openid profile email",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}), f"{state}.{verifier}"


def finish(code: str, state: str, kept: str) -> dict:
    """The person who signed in, as the provider describes them."""
    expected, _, verifier = kept.partition(".")
    if not code or not verifier or not hmac.compare_digest(state.encode(), expected.encode()):
        raise ValueError("this sign-in did not start in this browser, or took too long")
    known = provider()
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK, "code_verifier": verifier}
    auth = (quote(config.OIDC_CLIENT_ID, safe=""), quote(config.OIDC_CLIENT_SECRET, safe=""))
    if "client_secret_basic" not in known.get("token_endpoint_auth_methods_supported", ["client_secret_basic"]):
        form |= {"client_id": config.OIDC_CLIENT_ID, "client_secret": config.OIDC_CLIENT_SECRET}
        auth = None
    token = httpx.post(known["token_endpoint"], data=form, auth=auth, timeout=10).raise_for_status().json()["access_token"]
    return httpx.get(known["userinfo_endpoint"], headers={"authorization": f"Bearer {token}"}, timeout=10).raise_for_status().json()


def allowed(user: dict) -> str:
    """The entry of TISSERIN_OIDC_USERS that lets this person in; "" when there is none."""
    name = str(user.get("preferred_username") or "").strip().casefold()
    # An address nobody checked could be anyone's.
    email = str(user.get("email") or "").strip().casefold() if user.get("email_verified") in (True, "true") else ""
    for entry in config.OIDC_USERS:
        if entry == "*" or (email and (email == entry or entry[0] == "@" and email.endswith(entry)) if "@" in entry else name == entry):
            return entry
    return ""


def sign(text: str) -> str:
    return hmac.new(config.OIDC_CLIENT_SECRET.encode(), f"session:{text}".encode(), hashlib.sha256).hexdigest()


def session(entry: str) -> str:
    """What the browser shows afterwards. It names the entry: removed from the environment, it no longer opens anything."""
    text = f"{base64.urlsafe_b64encode(entry.encode()).decode().rstrip('=')}.{int(time.time()) + SECONDS}"
    return f"{text}.{sign(text)}"


def is_open(cookie: str) -> bool:
    text, _, signature = cookie.rpartition(".")
    if not text or not hmac.compare_digest(signature.encode(), sign(text).encode()):
        return False
    entry, _, end = text.partition(".")
    return int(end) > time.time() and entry_of(entry) in config.OIDC_USERS


def entry_of(text: str) -> str:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()


def renewed(cookie: str) -> str:
    """An open session starts again once a day, so it only ends when nobody uses it; "" when it is too early."""
    entry, end, _ = cookie.split(".")
    return session(entry_of(entry)) if int(end) - time.time() < SECONDS - 86400 else ""
