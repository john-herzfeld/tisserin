"""Grafana, Loki and Prometheus: what the nodes read, the alerts Grafana sends, and the two things Tisserin does there."""
import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import config
from .i18n import said, t
from .web import fetch

FIRING, RESOLVED, FOLDER = "firing", "resolved", "folder:"
MAX_SERIES = 50
MAX_SOURCES = 200
HIDDEN = {"alertname", "grafana_folder"}
ERRORS = (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError)
# What the tools measure about themselves: at the end of the list.
INTERNAL = ("go_", "process_", "prometheus_", "promhttp_", "pushgateway_", "scrape_", "net_")


def bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"} if token else {}


def get(url: str, params: dict | None = None) -> dict | list:
    if url.startswith("/"):
        raise ValueError("not configured")
    headers = {}
    if config.GRAFANA and url.startswith(config.GRAFANA):
        headers = bearer(config.GRAFANA_TOKEN)
    elif config.LOKI and url.startswith(config.LOKI + "/loki/"):
        headers = bearer(config.LOKI_TOKEN) | ({"x-scope-orgid": config.LOKI_TENANT} if config.LOKI_TENANT else {})
    elif config.PROMETHEUS and url.startswith(config.PROMETHEUS):
        headers = bearer(config.PROMETHEUS_TOKEN)
    return json.loads(fetch(url, params, headers, explain=True))["data"]


def shown(labels: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted(labels.items())) or "total"


def logs(query: str, minutes: int, lines: int = 200) -> str:
    """The last lines, oldest first."""
    now = time.time_ns()
    data = get(f"{config.LOKI}/loki/api/v1/query_range", {"query": query, "limit": lines, "direction": "backward",
                                                   "start": now - minutes * 60 * 10**9, "end": now})
    if data["resultType"] != "streams":
        raise ValueError("this query counts instead of reading lines")
    # The same line can come back in several streams when the query extracts labels.
    found = sorted((int(ns), s["stream"].get(config.LOKI_LABEL, ""), line) for s in data["result"] for ns, line in s["values"])
    if not found:
        return said("No line in {minutes} min for {query}", minutes=minutes, query=query)
    return "\n".join(f"{datetime.fromtimestamp(ns / 1e9, config.ZONE):%Y-%m-%d %H:%M:%S} {source} | {line}" for ns, source, line in found)


def count_logs(query: str, minutes: int) -> str:
    """How many lines each source wrote, the most first: one that writes a lot does not hide the others."""
    data = get(f"{config.LOKI}/loki/api/v1/query", {"query": f"sum by ({config.LOKI_LABEL}) (count_over_time({query}\n[{minutes}m]))"})
    found = sorted(((int(float(s["value"][1])), s["metric"].get(config.LOKI_LABEL, "?")) for s in data["result"]), key=lambda s: (-s[0], s[1]))
    rows = [f"{source}: {count}" for count, source in found[:MAX_SOURCES]]
    if (more := len(found) - MAX_SOURCES) > 0:
        rows.append(said("… and {count} more series", count=more))
    return "\n".join(rows) or said("No line in {minutes} min for {query}", minutes=minutes, query=query)


def metric(query: str) -> str:
    """The current value; one line per series when there are several."""
    data = get(f"{config.PROMETHEUS}/api/v1/query", {"query": query})
    if data["resultType"] == "scalar":
        return str(data["result"][1])
    if data["resultType"] != "vector":
        raise ValueError("this query returns a range; wrap it in a function such as avg_over_time")
    if len(data["result"]) == 1:  # a number, to calculate or compare
        return str(data["result"][0]["value"][1])
    rows = [f"{shown(s['metric'])}: {s['value'][1]}" for s in data["result"][:MAX_SERIES]]
    if (more := len(data["result"]) - MAX_SERIES) > 0:
        rows.append(said("… and {count} more series", count=more))
    return "\n".join(rows) or said("No data for {query}", query=query)


def metrics() -> list[dict]:
    """The metrics that exist. counter: only goes up, to be read over a period."""
    described = get(f"{config.PROMETHEUS}/api/v1/metadata")
    found = []
    for name in get(f"{config.PROMETHEUS}/api/v1/label/__name__/values"):
        if name.endswith(("_created", "_bucket")):
            continue
        about = (described.get(name) or described.get(name.removesuffix("_total").removesuffix("_count").removesuffix("_sum")) or [{}])[0]
        found.append({"name": name, "help": about.get("help", ""), "counter": about.get("type") == "counter" or name.endswith(("_total", "_count"))})
    return sorted(found, key=lambda m: (m["name"].startswith(INTERNAL), m["name"]))


def metric_labels(name: str) -> dict[str, list[str]]:
    """The labels that tell the series of a metric apart, with their current values."""
    found: dict[str, set[str]] = {}
    for series in get(f"{config.PROMETHEUS}/api/v1/query", {"query": name})["result"]:
        for label, value in series["metric"].items():
            found.setdefault(label, set()).add(value)
    return {label: sorted(values) for label, values in sorted(found.items()) if label != "__name__" and 1 < len(values) <= MAX_SERIES}


def rules() -> list[dict]:
    """Grafana's alert rules, with what is firing now and the labels their alerts carry."""
    found = []
    for group in get(f"{config.GRAFANA}/api/prometheus/grafana/api/v1/rules")["groups"]:
        folder = group.get("file", "")
        if config.GRAFANA_FOLDER and folder != config.GRAFANA_FOLDER:
            continue
        for rule in group["rules"]:
            if rule.get("type") == "recording":
                continue
            folder = (rule.get("labels") or {}).get(config.GRAFANA_GROUP_BY) or group.get("file", "")
            alerts, notes = rule.get("alerts") or [], rule.get("annotations") or {}
            firing = [a for a in alerts if a["state"].lower().startswith(("alerting", "firing"))]
            found.append({
                "name": rule.get("uid") or rule["name"], "title": rule["name"], "folder": folder,
                "help": notes.get("description") or notes.get("summary", ""), "count": len(firing),
                "firing": [(a.get("annotations") or {}).get("summary", "") for a in firing][:20],
                "labels": sorted({k for a in alerts for k in a["labels"] if not k.startswith("__")} - HIDDEN - {config.GRAFANA_GROUP_BY})})
    return sorted(found, key=lambda r: (r["folder"], r["title"]))


def sources() -> list[str]:
    """What wrote logs lately: the values of LOKI_LABEL."""
    return get(f"{config.LOKI}/loki/api/v1/label/{config.LOKI_LABEL}/values") or []


def received(payload: dict) -> list[dict]:
    """What a Grafana (or Alertmanager) webhook announces: one signal per alert. Repeated notifications of the same alert
    have the same id, so they start nothing twice."""
    signals = []
    for alert in payload["alerts"]:
        labels, notes = {k: str(v) for k, v in alert["labels"].items()}, alert.get("annotations") or {}
        name, status = labels.get("alertname", ""), RESOLVED if alert["status"] == RESOLVED else FIRING
        uid = re.search(r"/alerting/grafana/([^/?]+)/", alert.get("generatorURL") or "")
        key = alert.get("fingerprint") or hashlib.sha256(json.dumps(labels, sort_keys=True).encode()).hexdigest()[:16]
        kept = {k: v for k, v in labels.items() if k not in HIDDEN | {config.GRAFANA_GROUP_BY} and not k.startswith("__")}
        lines = [f"{said('Alert resolved') if status == RESOLVED else said('Alert')}: {name}", notes.get("summary", ""), notes.get("description", ""),
                 f"{said('Since')}: {alert.get('startsAt', '')}", f"{said('Labels')}: {shown(kept)}" if kept else ""]
        signals.append({"id": f"{key}:{status}:{alert.get('startsAt', '')}", "at": datetime.now(timezone.utc).isoformat(),
                        "text": "\n".join(filter(None, lines)), "status": status, "rule": uid[1] if uid else name, "title": name,
                        "folder": labels.get(config.GRAFANA_GROUP_BY) or labels.get("grafana_folder", ""), "severity": labels.get("severity", ""), "labels": kept})
    return signals


def post(path: str, content: dict) -> dict:
    answer = httpx.post(config.GRAFANA + path, json=content, headers=bearer(config.GRAFANA_TOKEN), timeout=20)
    if not answer.is_success:
        raise ValueError(f"Grafana: HTTP {answer.status_code}: {answer.text[:300]}")
    return answer.json()


def silence(context: dict[str, str], params: dict[str, str], text: str) -> str:
    """Silences the alert that started the run, for the same labels."""
    rule, labels = context.get("rule", ""), context.get("labels", "")
    if not rule:
        raise ValueError(t("No alert started this workflow: nothing to silence."))
    if "|" in rule + labels:
        raise ValueError(t("Several alerts came together: put Silence before Collect."))
    hours = float(params.get("hours", "").replace(",", ".") or 24)
    if not 0 < hours <= 720:
        raise ValueError(t("Hours: 720 at most."))
    now = datetime.now(timezone.utc)
    # A value may hold a comma: only cut before another name=.
    wanted = dict(part.split("=", 1) for part in re.split(r", (?=\w+=)", labels) if part)
    post("/api/alertmanager/grafana/api/v2/silences", {
        "matchers": [{"name": k, "value": v, "isRegex": False, "isEqual": True} for k, v in {"__alert_rule_uid__": rule, **wanted}.items()],
        "startsAt": now.isoformat(), "endsAt": (now + timedelta(hours=hours)).isoformat(), "createdBy": "Tisserin", "comment": text.strip()[:500] or "Tisserin"})
    return said("{alert} silenced for {hours} h", alert=context.get("title", rule), hours=f"{hours:g}")


def annotate(context: dict[str, str], params: dict[str, str], text: str) -> str:
    if not text.strip():
        raise ValueError(t("Nothing to write: connect some data."))
    post("/api/annotations", {"time": int(time.time() * 1000), "text": text[:2000], "tags": ["tisserin"]})
    return said("Annotation added")


BUILT_IN = {"grafana.silence": silence, "grafana.annotate": annotate}
