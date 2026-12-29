"""Is a service there? Asked from the settings page, before or after saving. ValueError, or an httpx error, says why not."""
import smtplib
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx

from . import databases, mail
from .i18n import t

SECONDS = 10


def look(url: str, method: str = "GET", headers: dict[str, str] | None = None, strict: bool = True, follow: bool = False) -> None:
    with httpx.stream(method, url, headers={"user-agent": "tisserin", **(headers or {})}, timeout=SECONDS, follow_redirects=follow) as answer:
        if strict and not answer.is_success:
            raise ValueError(f"HTTP {answer.status_code}")


def server(url: str) -> None:
    """Does something answer there, whatever it says?"""
    parts = urlsplit(url)
    look(f"{parts.scheme}://{parts.netloc}/", "OPTIONS", strict=False)


def bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"} if token else {}


def kafka(servers: str) -> None:
    from confluent_kafka import KafkaException
    from confluent_kafka.admin import AdminClient
    admin = AdminClient({"bootstrap.servers": servers})
    try:
        admin.list_topics(timeout=SECONDS)
    except KafkaException as error:
        raise ValueError(error.args[0].str()) from error


def service(name: str, found: dict[str, object]) -> None:
    """found: the settings to try, saved or not."""
    s = SimpleNamespace(**found)
    if not {"grafana": s.GRAFANA, "loki": s.LOKI, "prometheus": s.PROMETHEUS, "kafka": s.KAFKA, "email": s.SMTP}[name]:
        raise ValueError(t("Not set"))
    if name == "grafana":
        look(f"{s.GRAFANA}/api/prometheus/grafana/api/v1/rules", headers=bearer(s.GRAFANA_TOKEN))
    elif name == "loki":
        look(f"{s.LOKI}/loki/api/v1/labels", headers=bearer(s.LOKI_TOKEN) | ({"x-scope-orgid": s.LOKI_TENANT} if s.LOKI_TENANT else {}))
    elif name == "prometheus":
        look(f"{s.PROMETHEUS}/api/v1/query?query=1", headers=bearer(s.PROMETHEUS_TOKEN))
    elif name == "kafka":
        kafka(s.KAFKA)
    else:
        try:
            with mail.connect(s) as server:
                mail.sign_in(server, s)
        except smtplib.SMTPException as error:
            raise ValueError(str(error)) from error


def target(kind: str, slug: str, found: dict[str, object]) -> None:
    """An agent or an action is not called: its server only has to answer. A calendar or a database is really asked."""
    if kind == "databases":
        return databases.probe(found["DATABASES"][slug])
    wanted = found["AGENTS" if kind == "agents" else "ACTIONS" if kind == "actions" else "CALENDARS"][slug]
    if wanted.kind == "kafka":
        return kafka(found["KAFKA"])
    if wanted.kind != "http":
        raise ValueError(t("Set at deployment."))
    if kind != "calendars":
        return server(wanted.url)
    is_file = wanted.url.split("?")[0].endswith(".ics") or "?" in wanted.url
    look(wanted.url, "GET" if is_file else "PROPFIND", {**wanted.headers, **({} if is_file else {"depth": "0"})}, follow=is_file)
