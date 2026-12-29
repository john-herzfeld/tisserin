"""End to end, with a real database. Agents are played by a web server that answers later, or are small commands."""
import base64
import hashlib
import json
import os
import smtplib
import threading
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb


from tisserin import access, app as web, config, db, engine, failures, mail, monitoring, queues, sso, triggers
from tisserin.__main__ import main
from tisserin.config import ZONE, Target
from tisserin.graph import holds_something, Graph, Node, activation_errors, as_value, calculate, key_value, meets, next_time, structure_errors, value_error, rework
from tisserin.orders import first_line

from .conftest import HOOK, WORKER


def serve(handle):
    """handle(handler, body) -> (status, text)."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, text = handle(self, self.rfile.read(int(self.headers.get("content-length") or 0)))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(text.encode())
        do_POST = do_REPORT = do_GET

        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


REQUESTS: dict[str, list[dict]] = {}


def later(handler, body):
    REQUESTS.setdefault(handler.path[1:], []).append(json.loads(body))
    return 202, ""


_, TOOLS = serve(later)


def agent():
    """A new agent, which answers later."""
    name = f"a{uuid.uuid4().hex[:8]}"
    config.AGENTS[name] = Target("http", url=f"{TOOLS}/{name}")
    return name


def graph(nodes, *links):
    """nodes: {"id": ("type", "value")}; links: "a>b", "alert:firing>b", "a>union@aggregate"."""
    def edge(link):
        source, target = link.split(">")
        return dict(zip(("source", "output", "target", "input"), (*(source + ":").split(":")[:2], *(target + "@").split("@")[:2])))
    return {"nodes": [{"id": i, "type": t, "value": v} for i, (t, v) in nodes.items()], "edges": [edge(link) for link in links]}


def with_params(g, node, **params):
    next(n for n in g["nodes"] if n["id"] == node)["params"] = params
    return g


def save(client, g, enabled=True, name="W"):
    w = client.post("/api/workflows", json={"name": name}).json()
    return client.put(f"/api/workflows/{w['id']}", json={"name": name, "version": w["version"], "enabled": enabled, "graph": g})


def until(check, timeout=15):
    end = time.monotonic() + timeout
    while not (found := check()):
        assert time.monotonic() < end, db.query("SELECT node_id, status, error FROM steps ORDER BY created_at DESC LIMIT 10")
        time.sleep(0.05)
    return found


def received(name, count=1):
    """[(text, id)]"""
    until(lambda: len(REQUESTS.get(name, [])) >= count)
    assert len(REQUESTS[name]) == count
    return [(r["text"], r["id"]) for r in REQUESTS[name]]


def finish(client, **content):
    assert client.post("/api/finished", json=content, headers=HOOK).status_code == 202


def settled():
    """The engine has dealt with all that arrived."""
    until(lambda: not db.query("SELECT 1 FROM inbox"))


def started():
    """How many workflows the signals started."""
    settled()
    return db.one("SELECT coalesce(sum(workflows), 0) AS n FROM signals")["n"]


def announce(client, name, body, **headers):
    before = started()
    answer = client.post(f"/api/signals/{name}", json=body, headers=HOOK | headers)
    assert answer.status_code == 202, answer.text
    return started() - before


def alert(client, rule="memory", status="firing", severity="warning", folder="machines", **labels):
    since = labels.pop("since", uuid.uuid4().hex)
    body = {"alerts": [{"status": status, "labels": {"alertname": rule.title(), "grafana_folder": folder, "severity": severity, **labels},
                        "annotations": {"summary": f"{rule} on {labels.get('host')}"}, "startsAt": since, "fingerprint": "f",
                        "generatorURL": f"http://grafana/alerting/grafana/{rule}/view?orgId=1"}]}
    before = started()
    assert client.post("/api/alerts", json=body, headers=HOOK).status_code == 202
    return started() - before


def runs(client, workflow, count=1, status=None):
    def look():
        rows = client.get(f"/api/workflows/{workflow['id']}/runs").json()
        return rows if len(rows) >= count and (not status or rows[0]["status"] == status) else None
    return until(look) if count else client.get(f"/api/workflows/{workflow['id']}/runs").json()


def outputs(client, run):
    return [client.get(f"/api/runs/{run['id']}/steps/{s['key']}").json()["output"] for s in run["steps"]]


def start(client, w, node, output=""):
    answer = client.post(f"/api/workflows/{w['id']}/runs", json={"node": node, "output": output})
    assert answer.status_code == 201, answer.text


# --- access ---------------------------------------------------------------------------

def test_without_a_token_only_this_computer(client):
    assert client.get("/api/workflows").status_code == 200
    assert client.get("/api/workflows", headers={"host": "evil.example"}).status_code == 403  # a domain that points here
    assert client.post("/api/workflows", json={"name": "x"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/workflows", json={"name": "x"}, headers={"origin": "http://localhost:7474"}).status_code == 201


def test_with_a_token(monkeypatch):
    monkeypatch.setattr(config, "TOKEN", "secret")
    bare = TestClient(web.app, base_url="http://localhost:7474")
    assert bare.get("/api/workflows").status_code == 401 and bare.get("/api/language").status_code == 200
    assert bare.get("/api/workflows", headers={"authorization": "Bearer other"}).status_code == 401
    assert bare.post("/api/login", json={"token": "other"}).status_code == 401


def test_a_session_opens_the_api(client, monkeypatch):
    monkeypatch.setattr(config, "TOKEN", "secret")
    browser = TestClient(web.app, base_url="http://localhost:7474")
    assert "HttpOnly" in browser.post("/api/login", json={"token": "secret"}).headers["set-cookie"]
    assert browser.get("/api/workflows").status_code == 200
    assert TestClient(web.app).get("/api/workflows", headers={"authorization": "Bearer secret"}).status_code == 200


@pytest.fixture
def identity(monkeypatch):
    """A small OpenID provider. What it says of the person is in .user; what it was asked, in .asked."""
    class Provider(BaseHTTPRequestHandler):
        user, asked, refuses = {"preferred_username": "Ana"}, {}, ""

        def answer(self, content):
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(content).encode())

        def do_GET(self):
            if "openid-configuration" in self.path:
                return self.answer({f"{name}_endpoint": f"{address}/{name}" for name in ("authorization", "token", "userinfo")})
            Provider.asked["bearer"] = self.headers["authorization"]
            self.answer(Provider.user)

        def do_POST(self):
            Provider.asked |= {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["content-length"])).decode()).items()}
            Provider.asked["basic"] = self.headers["authorization"]
            self.answer({"error": Provider.refuses} if Provider.refuses else {"access_token": "for-ana"})

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    address = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name, value in {"OIDC_ISSUER": address, "OIDC_CLIENT_ID": "tisserin", "OIDC_CLIENT_SECRET": "s", "OIDC_USERS": {"ana"}}.items():
        monkeypatch.setattr(config, name, value)
    yield Provider
    server.shutdown()


def sign_in(browser, **changes):
    asked = {k: v[0] for k, v in parse_qs(urlsplit(browser.get("/api/login/start", follow_redirects=False).headers["location"]).query).items()}
    answer = browser.get("/api/login/callback", params={"code": "c", "state": asked["state"]} | changes, follow_redirects=False)
    return asked, answer.headers["location"]


def test_sign_in_with_openid(client, identity, monkeypatch):
    browser = TestClient(web.app, base_url="http://localhost:7474")
    assert browser.get("/api/workflows").status_code == 401  # even from this computer
    assert sign_in(browser, state="other")[1] == "/#refused"
    assert sign_in(browser, code="")[1] == "/#refused"
    asked, place = sign_in(browser)
    assert place == "/" and browser.get("/api/workflows").status_code == 200
    challenge = base64.urlsafe_b64encode(hashlib.sha256(identity.asked["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert asked["code_challenge"] == challenge and identity.asked["redirect_uri"] == asked["redirect_uri"]
    assert identity.asked["bearer"] == "Bearer for-ana" and identity.asked["basic"].startswith("Basic ")
    assert "set-cookie" not in browser.get("/api/workflows").headers  # signed in today
    start = sso.time.time()
    for days in (20, 40, 60):  # used now and then: never over
        monkeypatch.setattr(sso.time, "time", lambda: start + days * 86400)
        answer = browser.get("/api/workflows")
        assert answer.status_code == 200 and "Max-Age=2592000" in answer.headers["set-cookie"]
    forged = sso.session("ana")[:-1] + "x"
    assert not sso.is_open(forged) and not sso.is_open("") and not sso.is_open("a.b.c")
    monkeypatch.setattr(sso.time, "time", lambda: 9e9)
    assert browser.get("/api/workflows").status_code == 401  # over
    monkeypatch.undo()


def test_who_is_removed_no_longer_enters(client, identity, monkeypatch):
    browser = TestClient(web.app, base_url="http://localhost:7474")
    assert sign_in(browser)[1] == "/"
    monkeypatch.setattr(config, "OIDC_USERS", {"bob"})
    assert browser.get("/api/workflows").status_code == 401 and sign_in(browser)[1] == "/#refused"
    monkeypatch.setattr(config, "OIDC_ISSUER", "http://127.0.0.1:1")
    assert browser.get("/api/login/start", follow_redirects=False).headers["location"] == "/#unreachable"


@pytest.mark.parametrize("users, user, entry", [
    ({"ana"}, {"preferred_username": "ANA"}, "ana"), ({"ana"}, {"preferred_username": "bob"}, ""), ({"ana"}, {}, ""), ({"*"}, {}, "*"),
    ({"ana@x.org"}, {"email": "Ana@x.org", "email_verified": True}, "ana@x.org"),
    ({"ana@x.org"}, {"email": "ana@x.org"}, ""),  # not checked by the provider
    ({"ana@x.org"}, {"preferred_username": "ana@x.org"}, ""),  # a name anyone may take
    ({"@x.org"}, {"email": "bob@x.org", "email_verified": True}, "@x.org"), ({"@x.org"}, {"email": "bob@evilx.org", "email_verified": True}, "")])
def test_who_may_sign_in(monkeypatch, users, user, entry):
    monkeypatch.setattr(config, "OIDC_USERS", users)
    assert sso.allowed(user) == entry


def test_tools_have_their_own_token(client):
    assert client.post("/api/signals/shop.order", json={}).status_code == 401
    assert client.post("/api/finished", json={"id": "x"}, headers={"authorization": "Bearer other"}).status_code == 401
    assert client.post("/api/signals/shop.order?token=hook", json={}).status_code == 202
    assert client.post("/api/signals/shop.other", json={}, headers=HOOK).status_code == 404
    assert client.post("/api/signals/shop.order", content=b"x" * 1_000_000, headers=HOOK).status_code == 413
    assert client.post("/api/alerts", json={"nope": 1}, headers=HOOK).status_code == 400
    assert client.post("/api/finished", json=[], headers=HOOK).status_code == 400
    assert client.get("/api/nothing").status_code == 404


# --- tools ----------------------------------------------------------------------------

def test_commands(client):
    w = save(client, graph({"p": ("prompt", "é; $(id)"), "a": ("agent", "echo"), "b": ("agent", "failing")}, "p>a", "a>b"), False).json()
    start(client, w, "p")
    [run] = runs(client, w, status="failed")
    assert outputs(client, run) == ["é; $(id)", ""] and run["steps"][1]["error"] == "Exit code 3: nope"
    assert client.get(f"/api/runs/{run['id']}/steps/none").status_code == 404


def test_action_settings(client):
    g = with_params(graph({"s": ("signal", "github.issue"), "o": ("action", "tickets.create"), "a": ("agent", "echo")}, "s>o", "o>a"), "o", project="n{{number}}")
    w = save(client, g).json()
    announce(client, "github.issue", {"issue": {"number": 4, "body": "a b"}})
    assert outputs(client, runs(client, w, status="done")[0])[1] == "n4/a b"
    lost = save(client, with_params(g, "o", project="{{machine}}")).json()
    announce(client, "github.issue", {"issue": {"number": 5}})
    assert "{{machine}}" in runs(client, lost, status="failed")[0]["steps"][0]["error"]
    assert "Missing: project" in save(client, with_params(g, "o")).text
    # By a cable, for each item. What a cable was to bring is not looked for elsewhere.
    nodes = {"p": ("prompt", '[{"n": "x", "b": 1}, {"n": "y", "b": 2}]'), "e": ("foreach", ""), "n": ("keyvalue", "get"), "o": ("action", "tickets.create"), "z": ("preview", "")}
    g = with_params(with_params(graph(nodes, "p>e", "e>n", "e>o", "n>o@set.project", "o>z"), "n", key="n"), "o", project="typed")
    w = save(client, g, False).json()
    start(client, w, "p")
    shown = [client.get(f"/api/runs/{run['id']}/steps/{s['key']}").json()["output"] for run in runs(client, w, status="done") for s in run["steps"] if s["node_id"] == "o"]
    assert sorted(shown) == ['x/{"n": "x", "b": 1}', 'y/{"n": "y", "b": 2}']
    lost = save(client, with_params(g, "n", key="gone"), False).json()
    start(client, lost, "p")
    assert "Missing: project" in next(s["error"] for s in runs(client, lost, status="failed")[0]["steps"] if s["node_id"] == "o")


def test_http_answers(client):
    answers = iter([(200, "plain"), (200, '{"result": {"a": 1}, "url": "https://x/1"}'), (200, '{"error": "no"}'), (500, "down"), (200, '{"b": 2}')])
    server, url = serve(lambda *_: next(answers))
    config.AGENTS["now"] = Target("http", url=url, headers={"X-Key": "k"})
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", "now")}, "p>a"), False).json()
    seen = []
    for count in range(1, 6):
        start(client, w, "p")
        until(lambda: (rows := runs(client, w, count))[0]["status"] != "running")
        run = runs(client, w, count)[0]
        [step] = run["steps"]
        seen.append((step["status"], outputs(client, run)[0] or step["error"], step["url"]))
    server.shutdown()
    assert seen == [("done", "plain", ""), ("done", '{"a": 1}', "https://x/1"), ("failed", "no", ""), ("failed", "HTTP 500: down", ""), ("done", '{"b": 2}', "")]


def test_what_a_tool_receives(client):
    name = agent()
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", name)}, "p>a"), False).json()
    start(client, w, "p")
    received(name)
    [request] = REQUESTS[name]
    assert request["agent"] == name and request["callback"] == "http://localhost:7474/api/finished" and request["params"] == {}


def test_cancel_kills_the_command(client):
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", "slow")}, "p>a"), False).json()
    start(client, w, "p")
    until(lambda: WORKER["it"].tools.processes)
    [process] = WORKER["it"].tools.processes.values()
    assert client.post(f"/api/runs/{runs(client, w)[0]['id']}/cancel").status_code == 204
    assert process.wait(5) and runs(client, w)[0]["status"] == "cancelled"


def test_restart(client):
    """A command dies with the program; a tool that answers later does not."""
    name = agent()
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", "slow"), "b": ("agent", name)}, "p>a", "p>b"), False).json()
    start(client, w, "p")
    [(_, step)] = received(name)
    until(lambda: WORKER["it"].tools.processes)
    task = f"{step.split(':')[0]}:a"
    until(lambda: not db.query("SELECT 1 FROM tasks WHERE id = %s", step))
    db.query("UPDATE tasks SET worker = gen_random_uuid() WHERE id = %s", task)  # that of a worker nobody hears any more
    queues.give_back()
    settled()
    steps = {s["node_id"]: s for s in runs(client, w)[0]["steps"]}
    assert steps["a"]["error"] == "Interrupted by a restart." and steps["b"]["status"] == "sent"
    WORKER["it"].tools.stop(task)


# --- going from node to node ----------------------------------------------------------

def test_cron_chain_with_union(client):
    first, second = agent(), agent()
    w = save(client, graph({"c": ("cron", "0 9 * * 1-5"), "p": ("prompt", "Read the news"), "a": ("agent", first),
                            "q": ("prompt", "Sum up"), "f": ("union", ""), "b": ("agent", second)},
                           "c>p", "p>a", "a>f@trigger", "q>f@aggregate", "f>b")).json()
    [trigger] = w["triggers"]
    at = datetime.fromisoformat(trigger["next_at"])
    assert at > datetime.now(timezone.utc) and at.astimezone(ZONE).hour == 9
    db.query("UPDATE triggers SET next_at = now() - interval '3 days' WHERE workflow_id = %s", w["id"])
    [(prompt, step)] = received(first)
    assert prompt == "Read the news"
    finish(client, id=step, result="two flaws", url="https://tool/1")
    [(prompt, step)] = received(second)
    assert prompt == "Sum up\ntwo flaws"
    finish(client, id=step, result="over")
    [run] = runs(client, w, status="done")  # the missed time left once
    assert [(s["value"], s["status"]) for s in run["steps"]] == [(first, "done"), ("", "done"), (second, "done")]
    assert run["steps"][0]["url"] == "https://tool/1"
    assert client.get(f"/api/workflows/{w['id']}").json()["triggers"][0]["next_at"] == trigger["next_at"]


def test_a_late_answer_resumes_a_failed_run(client):
    first, second = agent(), agent()
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", first), "b": ("agent", second)}, "p>a", "a>b"), False).json()
    start(client, w, "p")
    [(_, step)] = received(first)
    finish(client, id=step, status="stopped")
    assert runs(client, w, status="failed")[0]["steps"][0]["error"] == "Stopped"
    finish(client, id=step, result="this time yes")
    assert received(second)[0][0] == "this time yes" and runs(client, w)[0]["status"] == "running"


def test_the_end_of_an_agent_fires_once_and_never_loops(client):
    watched, other = agent(), agent()
    one = save(client, graph({"a": ("agent", watched), "b": ("agent", other)}, "a>b")).json()
    two = save(client, graph({"b": ("agent", other), "a": ("agent", watched)}, "b>a")).json()
    finish(client, agent=watched, status="failed", error="no")
    event = uuid.uuid4().hex
    for _ in range(2):  # announced twice
        finish(client, agent=watched, id=event, result="found")
    [(prompt, step)] = received(other)
    assert prompt == "found"
    finish(client, id=step, result="handled")
    [(prompt, step)] = received(watched)
    assert prompt == "handled"
    finish(client, id=step, result="end")
    runs(client, two, status="done")
    time.sleep(0.5)
    assert len(runs(client, one, status="done")) == 1 and len(runs(client, two)) == 1


def test_a_command_starts_the_workflows_that_wait_for_it(client):
    name = agent()
    waiting = save(client, graph({"a": ("agent", "echo"), "b": ("agent", name)}, "a>b")).json()
    w = save(client, graph({"p": ("prompt", "chain"), "a": ("agent", "echo")}, "p>a"), False).json()
    start(client, w, "p")
    assert received(name)[0][0] == "chain"
    client.delete(f"/api/workflows/{waiting['id']}")


def test_only_the_branch_of_the_source_runs(client):
    name = agent()
    w = save(client, graph({"c": ("cron", "0 9 * * *"), "p": ("prompt", "morning"), "d": ("cron", "0 18 * * *"),
                            "q": ("prompt", "evening"), "r": ("prompt", "always"), "f": ("union", ""), "a": ("agent", name)},
                           "c>p", "p>a", "d>q", "q>f@trigger", "r>f@aggregate", "f>a")).json()
    start(client, w, "d")
    assert received(name)[0][0] == "evening\nalways"


def test_union_waits_for_all_branches(client):
    a, b, c = agent(), agent(), agent()
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", a), "b": ("agent", b), "f": ("union", ""), "c": ("agent", c)},
                           "p>a", "p>b", "a>f@trigger", "b>f@aggregate", "f>c"), False).json()
    start(client, w, "p")
    [(_, from_a)], [(_, from_b)] = received(a), received(b)
    finish(client, id=from_a, result="A")
    finish(client, id=from_b, status="failed", error="no")
    runs(client, w, status="failed")
    finish(client, id=from_b, result="B")
    assert received(c)[0][0] == "A\nB"


def test_union_without_waiting(client):
    fast, slow, last = agent(), agent(), agent()
    g = graph({"p": ("prompt", "x"), "a": ("agent", fast), "b": ("agent", slow), "f": ("union", ""), "c": ("agent", last)},
              "p>a", "p>b", "a>f@trigger", "b>f@aggregate", "f>c")
    g["nodes"][3]["wait"] = False
    start(client, save(client, g, False).json(), "p")
    finish(client, id=received(fast)[0][1], result="A")
    assert received(last)[0][0] == "A"


def test_each_cable_starts_the_agent(client):
    first, second, last = agent(), agent(), agent()
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", first), "b": ("agent", second), "c": ("agent", last)},
                           "p>a", "p>b", "a>c", "b>c"), False).json()
    start(client, w, "p")
    finish(client, id=received(first)[0][1], result="A")
    received(last)
    finish(client, id=received(second)[0][1], result="B")
    messages = received(last, 2)
    assert [m[0] for m in messages] == ["A", "B"] and [m[1].split(":")[1] for m in messages] == ["c", "c~2"]
    for _, step in messages:
        finish(client, id=step, result="over")
    assert sorted(s["key"] for s in runs(client, w, status="done")[0]["steps"]) == ["a", "b", "c", "c~2"]


def test_cancel_and_delete(client):
    first, second = agent(), agent()
    w = save(client, graph({"c": ("cron", "0 9 * * *"), "a": ("agent", first), "b": ("agent", second)}, "c>a", "a>b")).json()
    start(client, w, "c")
    [(_, step)] = received(first)
    client.post(f"/api/runs/{runs(client, w)[0]['id']}/cancel")
    finish(client, id=step, result="too late")
    time.sleep(0.5)
    assert [s["node_id"] for s in runs(client, w, status="cancelled")[0]["steps"]] == ["a"]
    assert client.delete(f"/api/workflows/{w['id']}").status_code == 204
    assert client.get(f"/api/workflows/{w['id']}").status_code == 404
    assert not db.query("SELECT 1 FROM triggers WHERE workflow_id = %s", w["id"])


def test_a_slow_reading_delays_nothing(client, monkeypatch):
    monkeypatch.setattr(monitoring, "metric", lambda query: time.sleep(4) or "late")
    slow = save(client, graph({"m": ("metric", "up"), "z": ("preview", "")}, "m>z"), False).json()
    start(client, slow, "m")
    runs(client, slow, 1, "running")
    name, began = agent(), time.monotonic()
    start(client, save(client, graph({"p": ("prompt", "hi"), "a": ("agent", name)}, "p>a"), False).json(), "p")
    received(name)
    assert time.monotonic() - began < 2
    assert outputs(client, runs(client, slow, 1, "done")[0])[-1] == "late"
    # Its worker dies: it is read again.
    start(client, slow, "m")
    until(lambda: db.query("UPDATE tasks SET worker = gen_random_uuid() WHERE worker IS NOT NULL AND light AND run_id::text = %s RETURNING 1", runs(client, slow, 2)[0]["id"]))
    queues.give_back()
    assert outputs(client, runs(client, slow, 2, "done")[0])[-1] == "late"


def test_what_waits_for_a_worker_is_counted_apart(client, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(monitoring, "metric", lambda query: go.wait(20) and "read")
    w = save(client, graph({"p": ("prompt", json.dumps(list(range(100)))), "e": ("foreach", ""), "m": ("metric", "up"), "z": ("preview", "")}, "p>e", "e>m", "m>z"), False).json()
    start(client, w, "p")
    counts = lambda: {s["status"]: s["count"] for s in runs(client, w)[0]["steps"] if s["node_id"] == "m"}  # noqa: E731
    try:
        found = until(lambda: (c := counts()).get("sent") and sum(c.values()) == 100 and c)
        assert found["queued"] > 20 and set(found) == {"sent", "queued"}
    finally:
        go.set()
    runs(client, w, 1, "done")
    assert counts() == {"done": 100}


def test_only_what_failed_is_done_again(client):
    first, then = agent(), agent()
    w = save(client, graph({"p": ("prompt", '["a", "b", "c"]'), "e": ("foreach", ""), "a": ("agent", first), "k": ("collect", "items"), "z": ("agent", then)}, "p>e", "e>a", "a>k", "k>z"), False).json()
    start(client, w, "p")
    asked = {text: step for text, step in received(first, 3)}
    for text, step in asked.items():
        finish(client, id=step, **({"error": "busy"} if text == "b" else {"result": text.upper()}))
    run = runs(client, w, 1, "failed")[0]
    again = lambda node: client.post(f"/api/runs/{run['id']}/retry", json={"node": node}).status_code  # noqa: E731
    assert [again("k"), again("z"), again("a")] == [409, 409, 202]
    assert received(first, 4)[-1] == ("b", asked["b"])
    assert runs(client, w, 1, "running") and again("a") == 409
    finish(client, id=asked["b"], result="B")
    text, step = received(then)[0]
    assert json.loads(text) == ["A", "B", "C"]
    finish(client, id=step, result="ok")
    runs(client, w, 1, "done")


def test_a_field_is_read_again_from_its_cable(client, monkeypatch):
    seen = []
    server, address = serve(lambda handler, body: seen.append((handler.path, json.loads(body))) or ((400, "no") if len(seen) == 1 else (200, "{}")))
    monkeypatch.setitem(config.ACTIONS, "plugin.tickets", replace(config.ACTIONS["plugin.tickets"], url=address + "/{{level}}"))
    run = ran(client, with_params(graph({"p": ("prompt", "text"), "q": ("prompt", "a title"), "t": ("action", "plugin.tickets")}, "p>t", "q>t@set.title"), "t", team="ops", level="high"))
    assert run["status"] == "failed" and client.post(f"/api/runs/{run['id']}/retry", json={"node": "t"}).status_code == 202
    until(lambda: len(seen) == 2)
    settled()
    assert seen[0] == seen[1] and "a title" in json.dumps(seen[1])
    assert until(lambda: db.one("SELECT status FROM runs WHERE id = %s", run["id"])["status"] == "done")
    server.shutdown()


def test_a_schema_goes_with_the_prompt(client):
    name, schema = agent(), json.dumps({"type": "object", "properties": {"state": {"type": "string"}}})
    nodes = {"c": ("cron", "0 9 * * *"), "p": ("prompt", "Answer with this schema"), "s": ("schema", schema), "u": ("union", ""), "a": ("agent", name)}
    w = save(client, graph(nodes, "c>u@trigger", "p>u@aggregate", "s>u@aggregate", "u>a"), False).json()
    start(client, w, "c")
    text = received(name)[0][0]
    assert text.startswith("Answer with this schema\n") and schema in text
    wrong = lambda value: value_error(Graph.model_validate(graph({"s": ("schema", value)})).nodes[0])  # noqa: E731
    assert wrong(schema) is None and all(map(wrong, ("", "{", "[]", '{"type": "object", "properties": {}}')))
    inside = {"type": "object", "properties": {"l": {"type": "array", "items": {"type": "object", "properties": {"k": {"type": "string", "enum": []}}}}}}
    assert wrong(json.dumps(inside)).startswith("k:")


def test_a_date_is_checked_before_it_leaves(client, monkeypatch):
    monkeypatch.setitem(config.ACTIONS, "book.add", config.parse_target("X", "printf '%s/%s' {{start:datetime}} {{end:datetime=}}"))
    nodes = {"p": ("json", '["2026-12-28T09:00", "2026-12-28T08:00:00Z", "2026-12-28", "tomorrow"]'), "e": ("foreach", ""), "b": ("action", "book.add")}
    run = ran(client, with_params(graph(nodes, "p>e", "e>b", "e>b@set.start"), "b", end="2026-12-29T10:00"))
    steps = [s for s in run["steps"] if s["node_id"] == "b"]
    assert [s["status"] for s in steps].count("done") == 3 and "tomorrow is not a date and time" in next(s["error"] for s in steps if s["status"] == "failed")
    assert "28/12 is not a date" in value_error(Node(id="b", type="action", value="book.add", params={"start": "28/12"}))


def test_a_long_loop_is_quick(client):
    chain = {f"m{i}": ("math", "add") for i in range(8)}
    ids = ["p", "e", *chain, "k", "z"]
    g = graph({"p": ("prompt", json.dumps(list(range(1000)))), "e": ("foreach", ""), **chain, "k": ("collect", "items"), "z": ("preview", "")}, *map(">".join, zip(ids, ids[1:])))
    for name in chain:
        with_params(g, name, value="1")
    w, began = save(client, g, False).json(), time.monotonic()
    start(client, w, "p")
    assert time.monotonic() - began < 15
    assert outputs(client, runs(client, w, 1, "done")[0])[-1] == json.dumps([n + 8 for n in range(1000)])
    shown = [s for s in runs(client, w)[0]["steps"] if s["node_id"] == "m7"]
    assert len(shown) == 20 and shown[0]["count"] == 1000 and shown[-1]["key"] == "m7~1000"


def test_old_runs_are_forgotten(client):
    w = save(client, graph({"p": ("prompt", "x"), "z": ("preview", "")}, "p>z"), False).json()
    for _ in range(22):
        start(client, w, "p")
    settled()
    db.query("UPDATE runs SET created_at = created_at - interval '80 days' WHERE workflow_id = %s", w["id"])
    count = lambda: db.one("SELECT count(*) AS n, (SELECT count(*) FROM steps s JOIN runs r ON r.id = s.run_id WHERE r.workflow_id = %s) AS steps FROM runs WHERE workflow_id = %s", w["id"], w["id"])
    engine.forget()
    assert count() == {"n": 22, "steps": 44}
    db.query("UPDATE runs SET created_at = created_at - interval '11 days' WHERE workflow_id = %s", w["id"])
    engine.forget()
    assert count() == {"n": 20, "steps": 40}


def test_no_answer_expires(client):
    name = agent()
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", name)}, "p>a"), False).json()
    start(client, w, "p")
    run_id = received(name)[0][1].split(":")[0]
    until(lambda: not db.query("SELECT 1 FROM tasks WHERE run_id = %s", run_id)), settled()
    until(lambda: db.query("UPDATE steps SET sent_at = now() - interval '25 hours' WHERE status = 'sent' AND run_id = %s RETURNING 1", run_id))
    engine.expire()
    assert runs(client, w, status="failed")


def test_sources(client, monkeypatch):
    def read(query):
        if query != "up":
            raise ValueError("HTTP 500")
        return "weather: é"
    monkeypatch.setattr(monitoring, "metric", read)
    direct, merged = agent(), agent()
    w = save(client, graph({"c": ("cron", "0 9 * * *"), "h": ("metric", "up"), "a": ("agent", direct),
                            "s": ("metric", "up"), "j": ("json", '{"a": 1}'), "f": ("union", ""), "b": ("agent", merged)},
                           "c>h", "h>a", "c>f@trigger", "s>f@aggregate", "j>f@aggregate", "f>b")).json()
    start(client, w, "c")
    assert received(direct)[0][0] == "weather: é"
    text = received(merged)[0][0]
    assert "weather: é" in text and '{"a": 1}' in text and ":\n\n" not in text
    broken = save(client, graph({"h": ("metric", "down"), "a": ("agent", "echo")}, "h>a"), False).json()
    start(client, broken, "h")
    assert "500" in runs(client, broken, status="failed")[0]["steps"][0]["error"]


def test_a_node_not_chosen_yet(client):
    """Kept in a draft, refused in what runs."""
    g = graph({"t": ("trigger", ""), "s": ("source", ""), "d": ("actionable", "")}, "t>s", "s>d")
    assert save(client, g, False).status_code == 200
    assert {"Choose what starts it.", "Choose what to read.", "Choose what to do."} <= {e["text"] for e in save(client, g).json()["detail"]["errors"]}
    w = save(client, graph({"p": ("prompt", "x"), "d": ("actionable", "")}, "p>d"), False).json()
    assert client.post(f"/api/workflows/{w['id']}/runs", json={"node": "p"}).status_code == 422


# --- signals and alerts ---------------------------------------------------------------

ISSUE = {"issue": {"number": 4, "title": "Crash", "user": {"login": "ada"}, "labels": [{"name": "bug"}, {"name": "New Comment"}], "body": "it breaks"}}


def test_signal_starts_matching_workflows_once(client):
    db.query("DELETE FROM signals WHERE name = 'github.issue'")
    name, off = agent(), agent()
    g = lambda target: graph({"s": ("signal", "github.issue"), "a": ("agent", target)}, "s>a")
    w, asleep = save(client, g(name)).json(), save(client, g(off), False).json()
    refused = client.post(f"/api/workflows/{asleep['id']}/runs", json={"node": "s"})
    assert refused.status_code == 422 and "nothing to replay" in refused.text
    headers = {"x-github-delivery": uuid.uuid4().hex}
    assert announce(client, "github.issue", ISSUE, **headers) >= 1 and announce(client, "github.issue", ISSUE, **headers) == 0
    assert received(name)[0][0] == "it breaks" and len(runs(client, w)) == 1
    start(client, asleep, "s")  # replays the last one, even when the workflow is off
    assert received(off)[0][0] == "it breaks"
    assert 'tisserin_signals{signal="github.issue",routed="true"} 1' in client.get("/metrics").text


def test_any_body_is_readable(client):
    name = agent()
    save(client, graph({"s": ("signal", "shop.order"), "a": ("agent", name)}, "s>a"))
    announce(client, "shop.order", {"total": 3})
    client.post("/api/signals/shop.order", content="plain text", headers=HOOK)
    announce(client, "shop.order", {"text": "given", "nul": "\u0000"})
    assert sorted(r[0] for r in received(name, 3)) == ["given", "plain text", '{\n  "total": 3\n}']


def test_filters(client):
    passed, never, merged = agent(), agent(), agent()

    def filtered(target, field, value):
        return save(client, with_params(graph({"s": ("signal", "github.issue"), "k": ("filter", value), "a": ("agent", target)}, "s>k", "k>a"), "k", field=field)).json()
    filtered(passed, "labels_list", "new comment")
    stopped = filtered(never, "number", "5")
    # Data stopped by a filter does not block the union that waited for it.
    g = graph({"s": ("signal", "github.issue"), "k": ("filter", "missing"), "l": ("filter", "BREAKS"), "p": ("prompt", "Sort"), "f": ("union", ""),
               "a": ("agent", merged)}, "s>l", "l>f@trigger", "s>k", "k>f@aggregate", "p>f@aggregate", "f>a")
    save(client, with_params(with_params(g, "k", field="text"), "l", field="text"))
    announce(client, "github.issue", ISSUE)
    assert received(passed)[0][0] == "it breaks" and received(merged)[0][0] == "Sort\nit breaks"
    assert not runs(client, stopped, 0)
    start(client, stopped, "s")  # asked for: the run is there, and says where it stopped
    assert [s["status"] for s in runs(client, stopped, status="done")[0]["steps"]] == ["skipped"]


def test_alert_reaches_only_what_is_linked(client):
    one, folder, ended = agent(), agent(), agent()
    save(client, with_params(graph({"g": ("alert", "memory"), "k": ("filter", "MARS"), "a": ("agent", one)}, "g:firing>k", "k>a"), "k", field="host"))
    save(client, graph({"g": ("alert", "folder:machines"), "a": ("agent", folder)}, "g:firing>a"))
    save(client, graph({"g": ("alert", "memory"), "a": ("agent", ended)}, "g:resolved>a"))
    silent = save(client, graph({"g": ("alert", "folder:jobs"), "a": ("agent", agent())}, "g:firing>a")).json()
    alert(client, host="venus")
    assert alert(client, host="mars", since="t0") == 2
    assert alert(client, host="mars", since="t0") == 0  # Grafana repeats itself
    alert(client, host="mars", status="resolved", since="t0")
    assert "Alert resolved: Memory" in received(ended)[0][0] and len(received(folder, 2)) == 2
    assert "memory on mars" in received(one)[0][0] and not runs(client, silent, 0)


def test_collect_waits_for_some_time(client):
    name = agent()
    w = save(client, graph({"g": ("alert", "folder:lab"), "r": ("collect", "30"), "p": ("prompt", "Sort"), "f": ("union", ""), "a": ("agent", name)},
                           "g:firing>r", "r>f@trigger", "p>f@aggregate", "f>a")).json()
    alert(client, folder="lab", host="mars")
    alert(client, folder="lab", host="venus")
    alert(client, folder="lab", host="mars", status="resolved")
    db.query("UPDATE held SET due_at = due_at - interval '1 hour' WHERE workflow_id = %s", w["id"])
    text = received(name)[0][0]
    assert text.startswith("Sort\n") and "grouped" not in text and "mars" in text and text.count("Resolved since") == 1 and "venus" in text
    assert db.one("SELECT context FROM runs WHERE workflow_id = %s ORDER BY created_at DESC LIMIT 1", w["id"])["context"]["host"] == "mars|venus"
    alert(client, folder="lab", host="mars")
    assert until(lambda: db.query("SELECT 1 FROM held WHERE workflow_id = %s", w["id"]))
    client.put(f"/api/workflows/{w['id']}", json={"name": "W", "version": w["version"], "enabled": False, "graph": w["graph"]})
    assert not db.query("SELECT 1 FROM held WHERE workflow_id = %s", w["id"])


def test_collect_waits_for_a_trigger(client):
    name = agent()
    g = graph({"g": ("alert", "folder:lab"), "c": ("cron", "0 18 * * *"), "k": ("collect", "trigger"), "a": ("agent", name)}, "g:firing>k", "c>k@now", "k>a")
    w = save(client, g)
    assert w.status_code == 200, w.text
    w = w.json()
    held = lambda: db.one("SELECT count(*) AS n FROM held WHERE workflow_id = %s", w["id"])["n"]
    start(client, w, "c")  # nothing has arrived: nothing leaves
    alert(client, folder="lab", host="mars")
    alert(client, folder="lab", host="venus")
    assert until(lambda: held() == 2)
    time.sleep(1)
    assert name not in REQUESTS and held() == 2
    start(client, w, "c")
    text = received(name)[0][0]
    assert "grouped" not in text and "mars" in text and "venus" in text and held() == 0
    # One start on both inputs: what it brings leaves at once.
    both = agent()
    w2 = save(client, graph({"p": ("prompt", "x"), "l": ("json", "[1]"), "k": ("collect", "trigger"), "a": ("agent", both)}, "p>l", "l>k", "l>k@now", "k>a"), False).json()
    start(client, w2, "p")
    assert received(both)[0][0] == "[1]"
    # Set to a delay, what waited for the trigger waits for the delay.
    alert(client, folder="lab", host="pluto")
    assert until(lambda: held() == 1)
    changed = w["graph"] | {"nodes": [n | {"value": "30"} if n["id"] == "k" else n for n in w["graph"]["nodes"]], "edges": [e for e in w["graph"]["edges"] if e.get("input") != "now"]}
    changed["nodes"] = [n for n in changed["nodes"] if n["id"] != "c"]
    answer = client.put(f"/api/workflows/{w['id']}", json={"name": "W", "version": w["version"], "enabled": True, "graph": changed})
    assert answer.status_code == 200, answer.text
    assert db.one("SELECT due_at < now() + interval '31 minutes' AS soon FROM held WHERE workflow_id = %s", w["id"])["soon"]
    a, c, p = ("agent", "echo"), ("cron", "0 9 * * *"), ("prompt", "x")
    assert errors({"c": c, "k": ("collect", "trigger"), "a": a}, "c>k@now", "k>a") == {"Input not connected."}
    assert errors({"c": c, "k": ("collect", "trigger"), "a": a}, "c>k", "k>a") == {"Missing trigger."}
    assert not structure_errors(Graph.model_validate(g)) and structure_errors(Graph.model_validate(graph({"c": c, "k": ("collect", "60")}, "c>k@now")))


def test_a_run_counts_what_left_by_each_output(client):
    w = save(client, with_params(graph({"p": ("prompt", '["1", "2", "x"]'), "e": ("foreach", "20"), "i": ("if", "number"), "k": ("collect", "trigger"), "z": ("preview", "")},
                                       "p>e", "e>i", "i:true>k", "i:false>k@now", "k>z"), "i"), False).json()
    start(client, w, "p")
    last, first = runs(client, w, 2, "done")
    assert first["passed"] == {"p:": 1, "e:": 3, "i:true": 2, "i:false": 1, "k:": 2} and last["passed"] == {"k:": 1, "z:": 1}


def test_collect_leaves_as_soon_as_a_reading_triggers_it(client, monkeypatch):
    monkeypatch.setattr(monitoring, "metric", lambda query: "up 1")
    w = save(client, graph({"m": ("metric", "up"), "k": ("collect", "trigger"), "p": ("preview", "")}, "m>k", "m>k@now", "k>p"), False).json()
    start(client, w, "m")
    last, first = runs(client, w, 2, "done")
    assert [last["source"], first["source"]] == ["k", "m"] and outputs(client, last)[-1] == "up 1"
    assert datetime.fromisoformat(last["created_at"]) - datetime.fromisoformat(first["created_at"]) < timedelta(seconds=3)


def ran(client, g, source="p"):
    w = save(client, g, False).json()
    start(client, w, source)
    return until(lambda: (r := runs(client, w)[0])["status"] != "running" and r)


def test_a_plugin_has_its_own_fields(client, monkeypatch):
    seen = []
    server, address = serve(lambda handler, body: seen.append((handler.path, handler.headers["authorization"], json.loads(body))) or (200, '{"result": "sent"}'))
    monkeypatch.setitem(config.ACTIONS, "plugin.tickets", replace(config.ACTIONS["plugin.tickets"], url=address + "/{{level}}"))
    offered = client.get("/api/config").json()
    [ticket] = [a for a in offered["actions"] if a["name"] == "plugin.tickets"]
    assert (ticket["label"], ticket["passes"], [(f["name"], f["type"], f["default"]) for f in ticket["form"]]) == (
        "New ticket", True, [("team", "checkboxes", None), ("level", "choice", "low"), ("title", "text", "")])
    assert offered["pluginProblems"] == [{"file": "broken.yaml", "text": "TISSERIN_PLUGIN_BROKEN_DATABASE_URL is not set"}]
    # The first line is the title, and the text goes on as it came.
    base = lambda **params: with_params(graph({"p": ("prompt", "## **It broke**\n\nSee the logs."), "j": ("preview", ""), "t": ("action", "plugin.tickets"), "z": ("preview", "")}, "p>j", "j>t", "t>z"), "t", **params)
    run = ran(client, base(team="ops,dev"))
    assert run["status"] == "done" and outputs(client, run)[-1] == "## **It broke**\n\nSee the logs."
    assert seen.pop() == ("/low", "Bearer t0k", {"title": "It broke", "to": ["ops", "dev"], "about": "ops,dev: See the logs.", "fixed": [1, True]})
    # A cable brings the title, even when it comes later than the text.
    name = agent()
    late = with_params(graph({"p": ("prompt", "the text"), "j": ("preview", ""), "a": ("agent", name), "t": ("action", "plugin.tickets"), "z": ("preview", "")},
                             "p>j", "j>t", "j>a", "a>t@set.title", "t>z"), "t", team="ops", level="high")
    w = save(client, late, False).json()
    start(client, w, "p")
    _, step = received(name)[0]
    assert not seen
    finish(client, id=step, result="From the agent")
    runs(client, w, 1, "done")
    assert seen.pop() == ("/high", "Bearer t0k", {"title": "From the agent", "to": ["ops"], "about": "ops: the text", "fixed": [1, True]})
    server.shutdown()
    said = lambda g: {e["text"] for e in activation_errors(Graph.model_validate(g))}
    assert said(base()) >= {"Missing: Team"} and said(base(team="ops,gone")) >= {"No longer a choice: Team"}
    assert structure_errors(Graph.model_validate(graph({"p": ("prompt", "x"), "t": ("action", "plugin.tickets")}, "p>t@set.team")))
    broken = graph({"p": ("prompt", "x"), "t": ("action", "plugin.broken")}, "p>t", "p>t@set.x")
    assert not structure_errors(Graph.model_validate(broken)) and any("broken.yaml" in text for text in said(broken))


def test_a_plugin_refused_or_a_command(client, monkeypatch):
    server, address = serve(lambda *_: (422, '{"error": "Already sent."}'))
    monkeypatch.setitem(config.ACTIONS, "plugin.tickets", replace(config.ACTIONS["plugin.tickets"], url=address))
    g = lambda action, **params: with_params(graph({"p": ("prompt", "x"), "j": ("preview", ""), "t": ("action", action), "z": ("preview", "")}, "p>j", "j>t", "t>z"), "t", **params)
    run = ran(client, g("plugin.tickets", team="ops"))
    assert run["status"] == "failed" and run["steps"][-1]["error"] == "Already sent."
    server.shutdown()
    assert outputs(client, ran(client, g("plugin.shout", word="$(id)")))[-1] == "$(id)! k3y"


def test_email(client, monkeypatch):
    sent = []

    class Server(smtplib.SMTP):
        def __init__(self): pass
        def __exit__(self, *_): pass
        def ehlo(self): pass
        def has_extn(self, name): return False
        def send_message(self, message): sent.append(message); return {}
    monkeypatch.setattr(mail, "connect", Server)
    g = lambda text, **params: with_params(graph({"p": ("prompt", text), "j": ("preview", ""), "t": ("action", "tisserin.email"), "z": ("preview", "")}, "p>j", "j>t", "t>z"), "t", **params)
    run = ran(client, g("Subject: Weekly report\n\n**Fine**, <b>all</b> ![x](https://spy.example/i.png)", to="ana@example.com, Bob <bob@example.com>"))
    assert run["status"] == "done", run
    [message] = sent
    assert (message["To"], message["Subject"], message["From"]) == ("ana@example.com, bob@example.com", "Weekly report", "Tisserin <tisserin@example.com>")
    html = message.get_body(("html",)).get_content()
    assert "<strong>Fine</strong>" in html and "<b>" not in html and "<img" not in html
    assert message.get_body(("plain",)).get_content().startswith("**Fine**")
    said = lambda **params: {e["text"] for e in activation_errors(Graph.model_validate(g("x", **params)))}
    assert said() >= {"Missing: To"} and said(to="ana@example.com, nobody") >= {"Not an email address: ana@example.com, nobody"} and said(to="a@else.example") >= {"Not in SMTP_ALLOWED: a@else.example"}
    monkeypatch.setattr(config, "SMTP_USERNAME", "u")
    run = ran(client, g("x", to="ana@example.com"))
    assert run["status"] == "failed" and "does not encrypt" in run["steps"][-1]["error"] and len(sent) == 1


@pytest.mark.parametrize("text, title, rest", [("One\nTwo", "One", "Two"), ("Alone", "Alone", "Alone"), ("# Objet : A\n\nB", "A", "B"),
                                               ("x" * 200 + "\nB", "x" * 149 + "…", "x" * 200 + "\nB")])
def test_first_line(text, title, rest):
    assert first_line(text) == (title, rest)


@pytest.fixture
def grafana(monkeypatch):
    seen = []

    def handle(handler, body):
        url = urlsplit(handler.path)
        query = parse_qs(url.query).get("query", [""])[0]
        seen.append((url.path, json.loads(body) if body else query))
        if query == "wrong":
            return 400, "parse error"
        if body:
            return 200, "{}"
        return 200, json.dumps({"data": {
            "/loki/api/v1/query_range": {"resultType": "streams", "result": [
                {"stream": {"container": "web"}, "values": [["1798104105934390465", "second"]]},
                {"stream": {"container": "web"}, "values": [["1798104101154906121", "first"]]}]},
            "/loki/api/v1/query": {"resultType": "vector", "result": [{"metric": {"container": "api"}, "value": [1, "3"]}, {"metric": {"container": "web"}, "value": [1, "12"]}]},
            "/loki/api/v1/label/container/values": ["web"],
            "/api/v1/query": {"resultType": "vector", "result": [{"metric": {"host": "mars"}, "value": [1, "1"]},
                                                                *([{"metric": {"host": "venus", "job": "x"}, "value": [1, "1"]}] if query == "up" else [])]},
            "/api/v1/label/__name__/values": ["go_gc", "node_load1", "jobs_created", "jobs_total"],
            "/api/v1/metadata": {"node_load1": [{"type": "gauge", "help": "1m load average."}]},
            "/api/prometheus/grafana/api/v1/rules": {"groups": [{"name": "all", "file": "machines", "rules": [
                {"uid": "memory", "name": "Memory", "annotations": {"description": "help"}, "alerts": [
                    {"state": "Alerting", "labels": {"alertname": "x", "host": "mars"}, "annotations": {"summary": "mars: 95 %"}},
                    {"state": "Normal", "labels": {"host": "venus"}}]}, {"type": "recording", "name": "r"}]}]},
        }.get(url.path)})
    server, address = serve(handle)
    for name in ("GRAFANA", "LOKI", "PROMETHEUS"):
        monkeypatch.setattr(config, name, address)
    yield seen
    server.shutdown()


def test_alert_brings_its_logs_and_metrics(client, grafana):
    name = agent()
    g = graph({"g": ("alert", "disk"), "l": ("logs", '{host=~"{{host}}"}'), "m": ("metric", 'up{host="{{host}}"}'),
               "f": ("union", ""), "a": ("agent", name)}, "g:firing>f@trigger", "l>f@aggregate", "m>f@aggregate", "f>a")
    assert save(client, g).status_code == 200
    alert(client, "disk", folder="other", host='ma"rs')
    text = received(name)[0][0]
    assert text.index("first") < text.index("second") and "Grafana alert" not in text and "Metric up" not in text
    assert {q for _, q in grafana} == {'{host=~"ma\\"rs"}', 'up{host="ma\\"rs"}'}


def test_logs_counted_per_source(client, grafana):
    w = save(client, with_params(graph({"b": ("button", ""), "l": ("logs", '{container=~".*e.*"}'), "p": ("preview", "")}, "b>l", "l>p"), "l", count="source", minutes="15")).json()
    client.post(f"/api/workflows/{w['id']}/runs", json={"node": "b", "output": ""})
    assert "web: 12\napi: 3" in outputs(client, runs(client, w, status="done")[0])
    assert grafana[-1][1].endswith("\n[15m]))")


def test_silence_targets_the_alert_of_the_run(client, grafana):
    w = save(client, with_params(graph({"g": ("alert", "disk-full"), "o": ("action", "grafana.silence")}, "g:firing>o"), "o", hours="2")).json()
    alert(client, "disk-full", folder="other", host="mars", mountpoint="/")
    assert "silenced for 2 h" in outputs(client, runs(client, w, status="done")[0])[0]
    [(path, sent)] = grafana
    assert path.endswith("/silences") and {m["name"]: m["value"] for m in sent["matchers"]} == {
        "__alert_rule_uid__": "disk-full", "host": "mars", "mountpoint": "/", "severity": "warning"}


def test_browse_monitoring(client, grafana):
    [rule] = client.get("/api/grafana").json()
    assert (rule["name"], rule["folder"], rule["count"], rule["firing"], rule["labels"]) == ("memory", "machines", 1, ["mars: 95 %"], ["host"])
    assert client.get("/api/logs").json() == ["web"]

    def attempt(**params):
        return client.get("/api/try", params=params)
    assert "second" in attempt(kind="logs", query='{container="web"}').json()["text"]
    assert attempt(kind="logs", query='{container=~".*e.*"}', minutes=5, count="source").json()["text"] == "web: 12\napi: 3"
    assert grafana[-1] == ("/loki/api/v1/query", 'sum by (container) (count_over_time({container=~".*e.*"}\n[5m]))')
    assert attempt(kind="metric", query="up").json()["text"].startswith("host=mars: 1")
    assert client.get("/api/metrics").json() == [{"name": "jobs_total", "help": "", "counter": True},
                                                 {"name": "node_load1", "help": "1m load average.", "counter": False}, {"name": "go_gc", "help": "", "counter": False}]
    assert client.get("/api/metrics/up").json() == {"host": ["mars", "venus"]}
    assert client.get("/api/metrics/up{}").status_code == 422
    refused = attempt(kind="logs", query="wrong")
    assert refused.status_code == 400 and "parse error" in refused.text
    assert attempt(kind="logs", query='{a="{{b}}"}').status_code == 400


def test_monitoring_down(client):
    assert client.get("/api/grafana").status_code == 502


# --- saving and checking --------------------------------------------------------------

def test_save_keeps_schedule_and_detects_conflict(client):
    g = graph({"c": ("cron", "0 9 * * *"), "a": ("agent", "echo")}, "c>a")
    w = save(client, g).json()
    at = lambda: db.one("SELECT next_at FROM triggers WHERE workflow_id = %s", w["id"])["next_at"]
    marker = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=3)
    db.query("UPDATE triggers SET next_at = %s WHERE workflow_id = %s", marker, w["id"])
    put = lambda version, **more: client.put(f"/api/workflows/{w['id']}", json={"name": "W", "enabled": True, "graph": g, "version": version, **more})
    second = put(w["version"]).json()
    assert at() == marker and put(w["version"]).status_code == 409
    g["nodes"][0]["value"] = "0 10 * * *"
    third = put(second["version"]).json()
    assert at().astimezone(ZONE).hour == 10
    put(third["version"], enabled=False)
    assert not db.query("SELECT 1 FROM triggers WHERE workflow_id = %s", w["id"])


def test_past_date_stays_quiet(client):
    soon = (datetime.now(ZONE) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    g = graph({"d": ("date", soon), "p": ("prompt", "x"), "a": ("agent", name := agent())}, "d>p", "p>a")
    w = save(client, g).json()
    db.query("UPDATE triggers SET next_at = now() WHERE workflow_id = %s", w["id"])
    received(name)
    again = client.put(f"/api/workflows/{w['id']}", json={"name": "W", "enabled": True, "graph": g, "version": w["version"]})
    assert again.status_code == 200 and again.json()["triggers"][0]["next_at"] is None
    g["nodes"][0]["value"] = "2020-01-01T10:00"
    assert save(client, g).json()["detail"]["errors"] == [{"node": "d", "text": "Past date."}]


@pytest.mark.parametrize("links, ok", [
    (["p>a", "a>b"], True), (["a>b", "b>a"], False), (["a>a"], False), (["a>p"], True), (["f>p"], True),
    (["a>c"], False), (["c>f"], False), (["c>f@trigger", "c>f@aggregate"], True), (["a>x"], False), (["a>b", "a>b"], False),
    (["f>a", "a>f@aggregate"], False), (["a>b@trigger"], False), (["a:out>b"], False), (["s>a"], True), (["s:firing>a"], False),
    (["s>k", "k>a"], True), (["a>r", "r>b"], True), (["a>k@trigger"], False), (["o>a"], True), (["g:firing>a"], True), (["g>a"], False)])
def test_structure(client, links, ok):
    g = graph({"p": ("prompt", ""), "a": ("agent", ""), "b": ("agent", ""), "c": ("cron", ""), "f": ("union", ""),
               "s": ("signal", ""), "k": ("filter", ""), "r": ("group", ""), "o": ("action", ""), "g": ("alert", "")}, *links)
    assert (structure_errors(Graph.model_validate(g)) == []) is ok
    assert save(client, g, enabled=False).status_code == (200 if ok else 400)


def errors(nodes, *links):
    return {e["text"] for e in activation_errors(Graph.model_validate(graph(nodes, *links)))}


def test_activation_errors(client):
    a, c, p = ("agent", "echo"), ("cron", "0 9 * * *"), ("prompt", "x")
    assert errors({}) == {"This workflow leads to no agent, action or preview."}
    assert errors({"c": c, "a": a}, "c>a") == set()
    assert errors({"p": p, "a": a}, "p>a") == errors({"c": c, "p": p, "a": a}, "c>a", "p>a") == {"Nothing starts it."}
    assert errors({"c": c, "p": p, "f": ("union", ""), "a": a}, "c>f@trigger", "p>f@aggregate", "f>a") == set()
    assert errors({"c": c, "f": ("union", ""), "a": a}, "c>f@trigger", "f>a") == {"Missing data."}
    assert errors({"p": p, "f": ("union", ""), "a": a}, "p>f@aggregate", "f>a") == {"Missing trigger.", "Nothing starts it."}
    assert errors({"c": c, "d": c, "f": ("union", ""), "a": a}, "c>f@trigger", "d>f@aggregate", "f>a") == {
        "Trigger and data never come from the same start."}
    assert errors({"c": ("cron", "61 9 * * *"), "p": ("prompt", " "), "a": ("agent", "unknown")}, "c>p", "p>a") == {
        "Invalid cron.", "Empty prompt.", "Choose an agent."}
    assert errors({"c": c, "j": ("json", "{"), "o": ("action", "x"), "a": a},
                  "c>j", "j>a", "c>o") == {"Invalid JSON.", "Choose an action."}
    refused = save(client, graph({"p": p}))
    assert refused.status_code == 422 and refused.json()["detail"]["errors"][0]["node"] == "p"


def test_values():
    def check(kind, chosen="", **params):
        return value_error(Node(id="x", type=kind, value=chosen, params=params))
    assert check("alert", "memory") is None and check("alert") == check("alert", "folder:") == "Choose an alert."
    assert check("if", "is", field="host", value="mars") is None and check("if", "like") == "Choose a condition." and "number" in check("if", "less", value="x")
    assert check("math", "add", value="{{n}}") is None and "number" in check("math", "add", value="x") and check("math", "power") == "Choose an operation."
    assert check("foreach", "20") is check("foreach") is None and check("foreach", "0") == check("foreach", "many") == "Invalid limit." and check("collect", "items", format="xml") == "Choose a format."
    assert check("collect", "60") is None and check("collect", "soon") == check("collect", "0") == check("logs", "{}", minutes="99999") == "Invalid duration."
    assert check("logs", "{}", count="source") is None and check("logs", "{}", count="x") == "Choose a format."
    assert check("logs") == "Empty query." and check("signal", "github") == "Choose a signal."
    assert check("action", "tickets.create", project="x") is None and "nope" in check("action", "tickets.create", nope="x")


def test_cron_uses_the_time_zone(client):
    summer, winter = datetime(2026, 7, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert next_time("cron", "0 9 * * *", summer).astimezone(timezone.utc).hour == 7
    assert next_time("cron", "0 9 * * *", winter).astimezone(timezone.utc).hour == 8
    assert datetime.fromisoformat(client.get("/api/cron", params={"expression": "*/5 * * * *"}).json())
    for bad in ("", "hello", "* * * * * *", "0 0 31 2 *"):
        assert client.get("/api/cron", params={"expression": bad}).status_code == 400, bad


def vevent(uid, start, *lines, length=1800):
    end = start + timedelta(seconds=length)
    return "\r\n".join(["BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", f"DTSTART:{start:%Y%m%dT%H%M%SZ}", f"DTEND:{end:%Y%m%dT%H%M%SZ}", *lines, "END:VEVENT"])


def refresh(whole=False):
    """The engine asks for the calendars, a worker reads them, the engine saves what they hold."""
    with db.pool.connection() as conn:
        conn.execute("UPDATE calendars SET asked_at = NULL" + (", held = ''" if whole else ""))
        engine.calendars.ask(conn)
    until(lambda: not db.query("SELECT 1 FROM tasks WHERE id LIKE 'calendar:%%'"))
    settled()


@pytest.fixture
def team(monkeypatch):
    """A CalDAV calendar: its events, to change at will. down: it does not answer."""
    held = type("Team", (), {"events": [], "down": False, "asked": []})()

    def handle(handler, body):
        held.asked.append((handler.command, handler.headers.get("authorization"), body.decode()))
        if held.down:
            return 503, ""
        whole = [f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\n{e}\r\nEND:VCALENDAR\r\n" for e in held.events]
        if handler.path.endswith(".ics"):
            return 200, "".join(whole)
        return 207, '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">' + "".join(
            f"<d:response><d:propstat><d:prop><c:calendar-data>{e.replace('&', '&amp;').replace('<', '&lt;')}</c:calendar-data></d:prop></d:propstat></d:response>" for e in whole) + "</d:multistatus>"
    server, held.address = serve(handle)
    monkeypatch.setattr(config, "CALENDARS", {"team": Target("http", url=f"{held.address}/team/", headers={"Authorization": "Basic x"})})
    db.query("DELETE FROM occurrences"), db.query("DELETE FROM calendars")
    yield held
    server.shutdown()


def waiting(client, value, *links, name="W", **params):
    """A workflow with an event and an agent."""
    found = agent()
    w = save(client, with_params(graph({"e": ("event", value), "a": ("agent", found)}, *links or ["e:start>a"]), "e", **params), name=name)
    assert w.status_code == 200, w.text
    return found, w.json()


def test_an_event_starts_a_workflow(client, team):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    team.events = [vevent("talk/1", now + timedelta(seconds=2), "SUMMARY:Talk with Ana", "DESCRIPTION:Bring the numbers\\, all of them", "LOCATION:Lyon",
                          "CATEGORIES:Sales,Visit", "ATTENDEE;CN=Ana:mailto:ana@x.test", length=2)]
    refresh()
    assert team.asked[0][:2] == ("REPORT", "Basic x") and "time-range" in team.asked[0][2]
    [event] = client.get("/api/events").json()["events"]
    assert (event["value"], event["title"], event["categories"]) == ("team/talk/1", "Talk with Ana", ["Sales", "Visit"])
    one, w = waiting(client, "team/talk/1", "e:start>a", "e:end>a")
    category, _ = waiting(client, "team/category:Sales")
    whole, _ = waiting(client, "team")
    other, _ = waiting(client, "team/category:Holidays")
    assert datetime.fromisoformat(min(x["next_at"] for x in w["triggers"])) == now + timedelta(seconds=2)
    texts = [text for text, _ in received(one, 2)]
    start = (now + timedelta(seconds=2)).astimezone(ZONE)
    assert texts[0].startswith(f"Talk with Ana\n{start:%Y-%m-%d %H:%M}") and texts[0].endswith("Lyon\nAna\n\nBring the numbers, all of them")
    assert received(category) and received(whole) and other not in REQUESTS
    assert {r["output"] for r in db.query("SELECT output FROM runs WHERE workflow_id = %s", w["id"])} == {"start", "end"}
    known = db.one("SELECT context FROM runs WHERE workflow_id = %s LIMIT 1", w["id"])["context"]
    assert (known["title"], known["category"], known["place"], known["guests"], known["calendar"]) == ("Talk with Ana", "Sales, Visit", "Lyon", "Ana", "team")
    refresh(whole=True)  # read again just after: nothing starts twice
    time.sleep(1)
    engine.fire_due()
    assert len(REQUESTS[one]) == 2 and len(REQUESTS[whole]) == 1


def test_a_run_follows_its_event(client, team):
    day = (datetime.now(ZONE) + timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
    utc = day.astimezone(timezone.utc)
    team.events = [vevent("daily", utc, "SUMMARY:Report", "RRULE:FREQ=DAILY;COUNT=3")]
    refresh()
    _, w = waiting(client, "team/daily", before="30")
    at = lambda: (found := client.get(f"/api/workflows/{w['id']}").json()["triggers"][0]["next_at"]) and datetime.fromisoformat(found)  # noqa: E731
    assert at() == day - timedelta(minutes=30)
    team.events = [vevent("daily", utc, "SUMMARY:Report", "RRULE:FREQ=DAILY;COUNT=3", f"EXDATE:{utc:%Y%m%dT%H%M%SZ}")]
    refresh()
    assert at() == day + timedelta(days=1, minutes=-30)
    team.down = True
    refresh()
    assert at() and "503" in client.get("/api/events").json()["problems"]["team"]
    team.down, team.events = False, []
    refresh()
    assert at() is None and client.get("/api/events").json() == {"problems": {}, "events": []}
    # As a file, with a whole day and a time without a zone.
    config.CALENDARS["team"] = Target("http", url=f"{team.address}/team.ics")
    team.events = ["BEGIN:VEVENT\r\nUID:daily\r\nDTSTAMP:20260101T000000Z\r\n" + f"DTSTART;VALUE=DATE:{day:%Y%m%d}\r\nEND:VEVENT", "BEGIN:VEVENT\r\nUID:broken\r\nEND:VEVENT"]
    refresh()
    assert team.asked[-1][0] == "GET" and at() == day.replace(hour=0) - timedelta(minutes=30)
    content = db.one("SELECT content FROM occurrences WHERE uid = 'daily'")["content"]
    assert content["start"] == content["end"] == f"{day:%Y-%m-%d}" and content["title"] == "Untitled"


def test_events_missed_during_an_outage(client, team):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    team.events = [vevent("hourly", now - timedelta(hours=5, minutes=30), "SUMMARY:Often", "RRULE:FREQ=HOURLY;COUNT=20"), vevent("once", now - timedelta(hours=2), "SUMMARY:Once")]
    refresh()
    found, w = waiting(client, "team")
    db.query("UPDATE triggers SET next_at = %s WHERE workflow_id = %s", now - timedelta(hours=4, minutes=30), w["id"])
    received(found, 2)
    time.sleep(0.3)
    assert sorted(text.split("\n")[0] for text in (r["text"] for r in REQUESTS[found])) == ["Often", "Once"]  # the series: once
    [trigger] = client.get(f"/api/workflows/{w['id']}").json()["triggers"]
    assert datetime.fromisoformat(trigger["next_at"]) == now + timedelta(minutes=30)
    # An event added just after its time still starts; one from long ago does not.
    late, _ = waiting(client, "team/category:Late")
    team.events += [vevent("late", now - timedelta(seconds=1), "SUMMARY:Late", "CATEGORIES:Late"), vevent("old", now - timedelta(hours=1), "SUMMARY:Old", "CATEGORIES:Late")]
    db.query("UPDATE calendars SET read_at = %s", now - timedelta(seconds=30))
    refresh()
    assert received(late)[0][0].startswith("Late")
    time.sleep(0.3)
    assert len(REQUESTS[late]) == 1


def test_run_an_event_by_hand(client, team):
    now = datetime.now(timezone.utc)
    found, w = waiting(client, "team/x")
    run = lambda output="start": client.post(f"/api/workflows/{w['id']}/runs", json={"node": "e", "output": output})  # noqa: E731
    assert "calendar" in run().text and run().status_code == 422 and run("").status_code == 400
    team.events = [vevent("x", now + timedelta(days=9), "SUMMARY:Coming"), vevent("y", now + timedelta(days=1), "SUMMARY:Other")]
    refresh()
    assert run().status_code == 201 and received(found)[0][0].startswith("Coming")
    assert [(e["text"]) for e in activation_errors(Graph.model_validate(graph({"e": ("event", "gone/x"), "a": ("agent", found)}, "e:start>a")))] == ["Choose an event."]


def test_a_workflow_that_fails_is_said_once(client):
    """At the first failure, then when it works again; never about itself, nor in a circle."""
    name = agent()
    watched = save(client, graph({"b": ("button", ""), "p": ("prompt", "Go"), "a": ("agent", name)}, "b>p", "p>a"), name="Daily").json()
    other = save(client, graph({"b": ("button", ""), "p": ("prompt", "Go"), "a": ("agent", "failing")}, "b>p", "p>a"), name="Other").json()
    asleep = save(client, graph({"p": ("prompt", "Go"), "a": ("agent", "failing")}, "p>a"), False, "Asleep").json()
    told = with_params(graph({"f": ("failure", "any"), "t": ("action", "tickets.create"), "a": ("agent", "failing")}, "f:failed>t", "f:recovered>t", "t>a"), "t", project="{{workflow}}-{{step}}-{{error}}")
    every = save(client, told, name="Every").json()
    one = save(client, graph({"f": ("failure", str(watched["id"])), "a": ("agent", "echo")}, "f:failed>a", "f:recovered>a"), name="One").json()

    def run(w, node, **answer):
        before = len(REQUESTS.get(name, []))
        client.post(f"/api/workflows/{w['id']}/runs", json={"node": node, "output": ""})
        if answer:
            until(lambda: len(REQUESTS.get(name, [])) > before)
            finish(client, id=REQUESTS[name][-1]["id"], **answer)
        until(lambda: not db.query("SELECT 1 FROM runs WHERE status = 'running' AND workflow_id = ANY(%s) UNION ALL SELECT 1 FROM inbox", [w["id"] for w in (watched, other, asleep, every, one)]))

    texts = lambda w: [r["output"] for r in db.query("SELECT output FROM runs WHERE workflow_id = %s ORDER BY created_at", w["id"])]  # noqa: E731
    first = lambda w: [r["input"] for r in db.query("SELECT s.input FROM steps s JOIN runs r ON r.id = s.run_id WHERE s.node_id = 'a' AND r.workflow_id = %s ORDER BY r.created_at", w["id"])]  # noqa: E731
    run(watched, "b", status="done", text="fine")
    run(asleep, "p")
    assert texts(one) == texts(every) == []
    run(watched, "b", status="failed", error="no answer")
    run(watched, "b", status="failed", error="still no answer")
    assert texts(one) == ["failed"] and len(texts(every)) == 1, "Every fails too, and does not start itself"
    run(watched, "b", status="done", text="fine")
    assert texts(one) == ["failed", "recovered"]
    failed, works = first(one)
    assert failed.startswith("Daily failed\nOn ") and "no answer" in failed and failed.endswith(f"/?open={watched['id']}") and works.startswith("Daily works again\nSince ")
    run(other, "b")
    assert len(texts(one)) == 2 and len(texts(every)) == 3 and first(every)[-1].startswith("Other-Failing-") and "nope" in first(every)[-1]
    answer = client.post(f"/api/workflows/{one['id']}/runs", json={"node": "f", "output": "failed"})
    assert answer.status_code == 201 and until(lambda: len(first(one)) == 3 and first(one)[-1]).startswith("Daily failed")
    assert [e["text"] for e in activation_errors(Graph.model_validate(graph({"f": ("failure", ""), "a": ("agent", name)}, "f:failed>a")))] == ["Choose a workflow."]


def test_a_workflow_starts_when_another_ends(client):
    """At every end, or every success, with its result; and what an agent repaired is done again, once."""
    name, next_one, repairer = agent(), agent(), agent()
    watched = save(client, graph({"b": ("button", ""), "p": ("prompt", "Go"), "a": ("agent", name), "z": ("preview", "")}, "b>p", "p>a", "a>z"), name="Daily").json()
    number = str(watched["id"])
    after = with_params(graph({"f": ("failure", number), "t": ("action", "tickets.create"), "a": ("agent", next_one)}, "f:succeeded>a", "f:finished>t"), "t", project="{{workflow}}-{{status}}")
    chained = save(client, after, name="Chained").json()
    repair = save(client, graph({"f": ("failure", number), "a": ("agent", repairer), "r": ("action", "tisserin.retry"), "z": ("preview", "")}, "f:failed>a", "a>r", "r>z"), name="Repair").json()
    status = lambda w: [r["status"] for r in db.query("SELECT status FROM runs WHERE workflow_id = %s ORDER BY created_at", w["id"])]  # noqa: E731
    starts = lambda w: [r["output"] for r in db.query("SELECT output FROM runs WHERE workflow_id = %s ORDER BY created_at, output", w["id"])]  # noqa: E731
    go = lambda: client.post(f"/api/workflows/{number}/runs", json={"node": "b", "output": ""}).status_code  # noqa: E731

    assert go() == 201
    finish(client, id=received(name)[0][1], result="All is well")
    text, step = received(next_one)[0]
    assert text == "All is well" and sorted(starts(chained)) == ["finished", "succeeded"] and not starts(repair)
    finish(client, id=step, result="ok")

    go()
    broken = received(name, 2)[1][1]
    finish(client, id=broken, error="disk full")
    text, step = received(repairer)[0]
    assert text.startswith("Daily failed\nOn ") and "disk full" in text
    finish(client, id=step, result="Disk emptied")
    assert received(name, 3)[2] == ("Go", broken), "the same step, in the same run"
    assert outputs(client, runs(client, repair, 1, "done")[0])[-1] == "Disk emptied", "the report goes on"
    finish(client, id=broken, result="Better")
    assert received(next_one, 2)[1][0] == "Better"
    until(lambda: status(watched) == ["done", "done"])

    # Repaired, but it fails again: nothing starts over, and the same run is not done a third time.
    go()
    broken = received(name, 4)[3][1]
    finish(client, id=broken, error="disk full")
    finish(client, id=received(repairer, 2)[1][1], result="Tried")
    received(name, 5)
    finish(client, id=broken, error="disk full")
    until(lambda: status(watched)[-1] == "failed")
    settled()
    assert len(starts(repair)) == 2
    with pytest.raises(ValueError, match="already done once"):
        failures.retry(broken.split(":")[0])
    with pytest.raises(ValueError):
        failures.retry("")

    problems = lambda g: [e["text"] for e in activation_errors(Graph.model_validate(g))]  # noqa: E731
    assert "Needs a Workflow trigger." in problems(graph({"b": ("button", ""), "p": ("prompt", "x"), "r": ("action", "tisserin.retry")}, "b>p", "p>r"))
    assert save(client, graph({"f": ("failure", "any"), "a": ("agent", name)}, "f:succeeded>a")).status_code == 400
    assert client.post(f"/api/workflows/{chained['id']}/runs", json={"node": "f", "output": "succeeded"}).status_code == 201


def test_a_workflow_calls_another(client):
    """A run of its own, whose results come back by each exit; a failure too, and what is repaired inside goes on outside."""
    worker, then, other, watcher = agent(), agent(), agent(), agent()
    inside = graph({"i": ("in", "Problem"), "d": ("in", "Place"), "u": ("union", ""), "a": ("agent", worker), "c": ("if", "contains"), "yes": ("out", "Fixed"), "no": ("out", "Left")},
                   "i>u@trigger", "d>u@aggregate", "u>a", "a>c", "c:true>yes", "c:false>no")
    fix = save(client, with_params(inside, "c", value="ok"), enabled=False, name="Fix").json()
    assert fix["enabled"], "no switch: on as soon as it is complete"
    listed = lambda: next(c for c in client.get("/api/calls").json() if c["id"] == fix["id"])  # noqa: E731
    assert listed()["start"] == "Problem" and listed()["inputs"] == [{"id": "d", "name": "Place"}] and {o["name"] for o in listed()["outputs"]} == {"Fixed", "Left"}
    number, nodes = str(fix["id"]), {"b": ("button", ""), "p": ("prompt", "Disk full"), "t": ("text", "on mars"), "x": ("call", str(fix["id"])), "z": ("agent", then), "w": ("agent", other)}
    outside = graph(nodes, "b>p", "p>x", "t>x@set.d", "x:out.yes>z", "x:out.no>w")
    w = save(client, outside, name="Caller").json()
    watch = save(client, graph({"f": ("failure", "any"), "a": ("agent", watcher)}, "f:failed>a"), name="Watch").json()
    go = lambda one=w: client.post(f"/api/workflows/{one['id']}/runs", json={"node": "b"}).status_code == 201  # noqa: E731

    assert go()
    text, step = received(worker)[0]
    assert text == "Disk full\non mars"
    finish(client, id=step, result="ok, emptied")
    text, step = received(then)[0]
    assert text == "ok, emptied"
    finish(client, id=step, result="thanks")
    assert runs(client, w, 1, "done") and runs(client, fix, 1, "done")
    settled()
    assert other not in REQUESTS

    # It fails: said once, by the one that failed; repaired there, the caller goes on.
    assert go()
    broken = received(worker, 2)[1][1]
    finish(client, id=broken, error="no access")
    until(lambda: [r["status"] for r in client.get(f"/api/workflows/{w['id']}/runs").json()][0] == "failed")
    failed = client.get(f"/api/workflows/{w['id']}/runs").json()[0]
    assert next(s for s in failed["steps"] if s["type"] == "call")["error"] == "Fix: no access"
    settled()
    assert len(received(watcher)) == 1 and received(watcher)[0][0].startswith("Fix failed")
    assert client.post(f"/api/runs/{failed['id']}/retry", json={"node": "x"}).status_code == 202
    assert received(worker, 3)[2] == ("Disk full\non mars", broken), "the same run goes on, from what failed"
    finish(client, id=broken, result="nothing to do")
    finish(client, id=received(other)[0][1], result="noted")
    runs(client, w, 2, "done")
    client.delete(f"/api/workflows/{watch['id']}")

    # By its output Failed, the caller deals with it.
    careful = save(client, graph(nodes, "b>p", "p>x", "t>x@set.d", "x:failed>w", "x:out.yes>z"), name="Careful").json()
    assert go(careful)
    finish(client, id=received(worker, 4)[3][1], error="no access")
    text, step = received(other, 2)[1]
    assert text.startswith("Fix failed") and "no access" in text
    finish(client, id=step, result="seen")
    runs(client, careful, 1, "done")

    # Cancelled with the run that called it.
    assert go()
    received(worker, 5)
    client.post(f"/api/runs/{client.get(f'/api/workflows/{w['id']}/runs').json()[0]['id']}/cancel")
    until(lambda: client.get(f"/api/workflows/{number}/runs").json()[0]["status"] == "cancelled")


def test_what_a_call_refuses(client):
    put = lambda w, g, enabled=False: client.put(f"/api/workflows/{w['id']}", json={"name": w["name"], "version": client.get(f"/api/workflows/{w['id']}").json()["version"], "enabled": enabled, "graph": g})  # noqa: E731
    inside = graph({"i": ("in", ""), "a": ("agent", "echo"), "o": ("out", ""), "o2": ("out", "")}, "i>a", "a>o", "a>o2")
    one = save(client, inside, name="One").json()
    call = lambda w: graph({"i": ("in", ""), "x": ("call", str(w["id"])), "o": ("out", "")}, "i>x", "x:out.o>o")  # noqa: E731
    two = save(client, call(one), name="Two").json()
    assert two["enabled"]
    looped = put(one, call(two))
    assert looped.status_code == 400 and "call itself" in looped.text
    assert put(one, call(one)).status_code == 400
    assert client.delete(f"/api/workflows/{one['id']}").status_code == 409
    assert "Two" in put(one, graph({"i": ("in", ""), "a": ("agent", "echo")}, "i>a")).text, "its exit is used"
    assert put(one, graph({"i": ("in", ""), "a": ("agent", ""), "o": ("out", "")}, "i>a", "a>o")).status_code == 422, "it could no longer run"
    assert put(one, graph({"i": ("in", ""), "a": ("agent", "echo"), "o": ("out", "")}, "i>a", "a>o")).status_code == 200, "nobody uses the other"
    off = save(client, graph({"b": ("button", ""), "x": ("call", str(two["id"])), "z": ("preview", "")}, "b>x", "x:out.o>z"), False, name="Off").json()
    assert put(two, graph({"i": ("in", ""), "a": ("agent", "echo")}, "i>a")).status_code == 200
    assert len(client.get(f"/api/workflows/{off['id']}").json()["graph"]["edges"]) == 1, "off: the cable without a socket is gone"
    assert save(client, graph({"b": ("button", ""), "x": ("call", str(two["id"])), "z": ("preview", "")}, "b>x", "x:out.gone>z"), False).status_code == 400
    problems = lambda g: [e["text"] for e in activation_errors(Graph.model_validate(g))]  # noqa: E731
    assert "With an In, nothing else starts this workflow." in problems(graph({"i": ("in", ""), "b": ("button", ""), "a": ("agent", "echo")}, "i>a", "b>a"))
    assert "Needs an In." in problems(graph({"b": ("button", ""), "p": ("prompt", "x"), "o": ("out", "")}, "b>p", "p>o"))
    refused = save(client, graph({"b": ("button", ""), "x": ("call", "999999")}, "b>x"))
    assert refused.status_code == 422 and "no longer be called" in refused.text


def group(client, name, g, status=201):
    answer = client.post("/api/groups", json={"name": name, "graph": g})
    assert answer.status_code == status, answer.text
    return answer.json()["id"] if status == 201 else answer.json()["detail"]["message"]


def saved_group(client, number, g, status=204):
    now = next(x for x in client.get("/api/groups").json() if x["id"] == number)
    answer = client.put(f"/api/groups/{number}", json={"name": now["name"], "version": now["version"], "graph": g})
    assert answer.status_code == status, answer.text
    return "" if status == 204 else answer.json()["detail"]["message"]


def test_a_linked_group_is_shared(client):
    """What it holds runs in every workflow that links it, and a change goes to all of them."""
    name, then = agent(), agent()
    held = graph({"in": ("input", "Report"), "a": ("agent", name), "note": ("note", "Here"), "out": ("output", "")}, "in>a", "a>out")
    number = group(client, "Sum up", held)
    around = lambda *more: graph({"b": ("button", ""), "p": ("prompt", "Go"), "n": ("note", "Mine"), "g": ("linked", str(number)), "z": ("agent", then)}, "b>p", "p>g@in", "g:out>z", *more)  # noqa: E731
    one, two = (save(client, around(), name=n).json() for n in ("One", "Two"))
    assert {n["type"] for n in one["graph"]["nodes"]} == {"button", "prompt", "note", "linked", "agent"}, "the editor gets what it draws"
    assert next(g for g in client.get("/api/groups").json() if g["id"] == number)["workflows"] == ["One", "Two"]

    def run(w, by, count):
        assert client.post(f"/api/workflows/{w['id']}/runs", json={"node": "b"}).status_code == 201
        until(lambda: len(REQUESTS.get(by, [])) == count)
        finish(client, id=REQUESTS[by][-1]["id"], status="done", result="short")
    run(one, name, 1)
    assert REQUESTS[name][0]["text"] == "Go" and REQUESTS[name][0]["id"].endswith(":g--a")
    assert received(then)[0][0] == "short"

    other = agent()
    changed = graph({"in": ("input", "Report"), "a": ("agent", other), "out": ("output", "")}, "in>a", "a>out")
    saved_group(client, number, changed)
    run(two, other, 1)
    run(one, other, 2)
    assert client.get(f"/api/workflows/{one['id']}").json()["version"] == one["version"], "an open tab can still be saved"

    assert "One" in saved_group(client, number, graph({"in": ("input", "Report"), "a": ("agent", other)}, "in>a"), 422)
    assert "One: " in saved_group(client, number, graph({"in": ("input", "Report"), "a": ("agent", "gone"), "out": ("output", "")}, "in>a", "a>out"), 422)
    assert client.delete(f"/api/groups/{number}").status_code == 409
    for w in (one, two):
        client.put(f"/api/workflows/{w['id']}", json={"name": w["name"], "version": w["version"], "enabled": False, "graph": around()})
    saved_group(client, number, graph({"in": ("input", "Report"), "a": ("agent", other)}, "in>a"))
    now = client.get(f"/api/workflows/{one['id']}").json()
    assert len(now["graph"]["edges"]) == 2 and now["version"] == one["version"] + 2, "off: the cable without a socket is gone"
    for w in (one, two):
        client.delete(f"/api/workflows/{w['id']}")
    assert client.delete(f"/api/groups/{number}").status_code == 204


def test_what_a_group_refuses(client):
    assert "trigger" in group(client, "X", graph({"b": ("button", ""), "a": ("agent", "echo")}, "b>a"), 422)
    assert "group" in group(client, "X", graph({"g": ("linked", "1")}), 422)
    number = str(group(client, "Two agents", graph({"i": ("input", ""), "a": ("agent", "echo"), "b": ("agent", "gone"), "o": ("output", "")}, "i>a", "a>b", "b>o")))
    w = graph({"c": ("button", ""), "p": ("prompt", "Go"), "g": ("linked", number)}, "c>p", "p>g@i")
    assert (refused := save(client, w)).status_code == 422 and [e["node"] for e in refused.json()["detail"]["errors"]] == ["g"], "said on the link"
    assert save(client, graph({"p": ("prompt", "Go"), "g": ("linked", number)}, "p>g@x"), False).status_code == 400
    assert save(client, graph({"p": ("prompt", "Go"), "i": ("input", "")}), False).status_code == 400
    assert save(client, graph({"g": ("linked", "999999")}), False).status_code == 400
    assert save(client, graph({"g": ("linked", number), "a": ("agent", "echo")}, "g:o>a", "a>g@i"), False).status_code == 400, "a loop"
    layout = {"n": {"x": 1, "y": 2, "width": 300, "height": 90}}
    made = client.post("/api/workflows", json={"name": "Noted", "graph": graph({"n": ("note", "Hello")}), "layout": layout}).json()
    assert made["graph"]["nodes"][0]["value"] == "Hello" and made["layout"]["n"]["width"] == 300


def test_a_shared_schema_in_a_group(client):
    schema = lambda key: json.dumps({"type": "object", "properties": {key: {"type": "string"}}})  # noqa: E731
    name = f"s{uuid.uuid4().hex[:6]}"
    assert client.put(f"/api/schemas/{name}", json={"content": schema("end")}).status_code == 200
    held = with_params(graph({"i": ("input", ""), "s": ("schema", schema("end")), "u": ("union", ""), "a": ("agent", "echo"), "o": ("output", "")}, "i>u@trigger", "s>u@aggregate", "u>a", "a>o"), "s", schema=name)
    number = group(client, "Asks", held)
    w = save(client, with_params(graph({"c": ("button", ""), "p": ("prompt", "Go"), "g": ("linked", str(number)), "k": ("keyvalue", "get"), "z": ("agent", "echo")}, "c>p", "p>g@i", "g:o>k", "k>z"), "k", key="end")).json()
    [effect] = client.put(f"/api/schemas/{name}", json={"content": schema("until"), "version": 1, "renamed": [{"path": ["end"], "name": "until"}]}).json()
    assert effect["renamed"] == ["until"]
    now = client.get(f"/api/workflows/{w['id']}").json()
    assert next(n for n in now["graph"]["nodes"] if n["id"] == "k")["params"] == {"key": "until"}
    kept = next(g for g in client.get("/api/groups").json() if g["id"] == number)["graph"]
    assert "until" in next(n for n in kept["nodes"] if n["id"] == "s")["value"]
    assert client.delete(f"/api/schemas/{name}").status_code == 409


def off(g, *nodes):
    for node in g["nodes"]:
        node["off"] = node["id"] in nodes
    return g


def test_a_node_that_is_off_lets_everything_through(client):
    first, last = agent(), agent()
    g = graph({"c": ("cron", "0 9 * * *"), "p": ("prompt", "Hello"), "a": ("agent", first), "k": ("filter", "never"), "g": ("group", "60"), "b": ("agent", last)},
              "c>p", "p>a", "a>k", "k>g", "g>b")
    with_params(g, "k", field="text")
    w = save(client, off(g, "a", "k", "g")).json()
    start(client, w, "c")
    assert received(last)[0][0] == "Hello" and first not in REQUESTS
    [run] = runs(client, w)
    assert [(s["value"], s["off"]) for s in run["steps"]][:1] == [(first, True)] and not run["steps"][-1]["off"]
    # A start that is off starts nothing, and its settings do not matter; back on, it waits for its next time.
    w = client.put(f"/api/workflows/{w['id']}", json={"name": "W", "version": w["version"], "enabled": True, "graph": off(g, "c")}).json()
    assert w["enabled"] and w["triggers"] == []
    assert "off" in client.post(f"/api/workflows/{w['id']}/runs", json={"node": "c"}).text
    w = client.put(f"/api/workflows/{w['id']}", json={"name": "W", "version": w["version"], "enabled": True, "graph": off(g)}).json()
    assert w["triggers"][0]["next_at"]
    assert activation_errors(Graph.model_validate(off(graph({"c": ("cron", "0 9 * * *"), "a": ("agent", "gone"), "b": ("agent", last)}, "c>a", "a>b"), "a"))) == []


def test_off_around_a_union(client):
    first, last = agent(), agent()
    g = graph({"c": ("cron", "0 9 * * *"), "q": ("prompt", "Read"), "a": ("agent", first), "p": ("prompt", "Sum up"), "h": ("metric", "up"), "u": ("union", ""), "b": ("agent", last)},
              "c>q", "q>a", "a>u@trigger", "p>u@aggregate", "h>u@aggregate", "u>b")
    w = save(client, off(g, "a", "h")).json()
    start(client, w, "c")
    assert received(last)[0][0] == "Read\nSum up"  # what the agent would have received, without the metric
    w = save(client, off(graph({"c": ("cron", "0 9 * * *"), "q": ("prompt", "Read"), "p": ("prompt", "Sum up"), "u": ("union", ""), "b": ("agent", last)},
                               "c>q", "q>u@trigger", "p>u@aggregate", "u>b"), "p")).json()
    start(client, w, "c")
    assert received(last, 2)[1][0] == "Read"


def test_layout_stays_out_of_the_definition(client):
    g = graph({"c": ("cron", "0 9 * * *"), "a": ("agent", "echo")}, "c>a")
    w = save(client, g).json()
    assert w["graph"] == {"nodes": g["nodes"], "edges": [{"source": "c", "target": "a"}]} and w["layout"] == {}
    body = {"name": "W", "enabled": True, "graph": g}
    w = client.put(f"/api/workflows/{w['id']}", json={**body, "version": w["version"], "layout": {"a": {"x": 5, "y": 6}, "gone": {"x": 1}}}).json()
    assert w["layout"] == {"a": {"x": 5, "y": 6, "collapsed": False}}
    w = client.put(f"/api/workflows/{w['id']}", json={**body, "version": w["version"]}).json()
    assert w["layout"]["a"]["x"] == 5


def test_config(client):
    found = client.get("/api/config").json()
    assert found["timezone"] == "Europe/Paris" and {"slug": "echo", "name": "Echo"} in found["agents"]
    assert {s["name"]: s["fields"] for s in found["signals"]}["github.issue"] == ["number", "title", "author", "labels_list"]
    assert {s["name"]: s["topic"] for s in found["signals"]}["github.issue"] == config.KAFKA_SIGNALS + "github.issue"
    assert {a["name"]: a["fields"] for a in found["actions"] if "form" not in a} == {"grafana.annotate": [], "grafana.silence": ["hours"], "tickets.create": ["project"]}


def test_unknown_answers_are_ignored(client):
    finish(client, id=f"{uuid.uuid4()}:a", result="x")
    finish(client, id="-" * 36 + ":a", result="x")
    finish(client, id="nothing", result="x")
    settled()


def test_command_line(client, capsys):
    w = save(client, graph({"c": ("cron", "0 9 * * *"), "a": ("agent", "echo")}, "c>a"), name="Rhythm").json()
    main(["schedule", "Rhythm", "--cron", "0 11 * * 1"])
    assert "0 9 * * * -> 0 11 * * 1. Next: " in capsys.readouterr().out
    assert client.get(f"/api/workflows/{w['id']}").json()["graph"]["nodes"][0]["value"] == "0 11 * * 1"
    for cron in ("* * * * *", "0 0 1 1 *", "x"):
        with pytest.raises(SystemExit):
            main(["schedule", "Rhythm", "--cron", cron])
    main(["workflows"])
    assert next(x for x in json.loads(capsys.readouterr().out) if x["name"] == "Rhythm")["agents"] == ["echo"]


def test_key_value():
    data = '{"a": {"b": [1, {"c": "x"}]}, "d.e": 1, "é": null}'
    for path, found in {"a.b.1.c": "x", "a.b.c": '["x"]', "d.e": "1", "a.b.0": "1", "é": None, "nope": None, "a.b.9": None, "a": '{"b": [1, {"c": "x"}]}'}.items():
        assert key_value("get", data, path) == found, path
    assert key_value("get", '{"a": false}', "a") == "false" and key_value("get", '{"a": 0}', "a") == "0"
    assert json.loads(key_value("set", "{}", "a.b", "x y")) == {"a": {"b": "x y"}} and key_value("set", '{"a": 1}', "a", '{"b": 2}') == '{"a": {"b": 2}}'
    assert key_value("set", "[1, 2]", "1", "3") == "[1, 3]" and key_value("set", '{"a.b": 1}', "a.b", "2") == '{"a.b": 2}'
    assert key_value("remove", '{"a": {"b": 1}, "c": 2}', "a.b") == '{"a": {}, "c": 2}' and key_value("remove", '{"a": 1}', "x.y") == '{"a": 1}'
    assert key_value("remove", "[1, 2]", "0") == "[2]" and key_value("remove", "[1]", "x") == "[1]"
    for operation, text, key in (("get", "plain", "a"), ("get", "NaN", "a"), ("get", "[" * 100_000, "a"), ("set", "[1]", "x"), ("set", "3", "x")):
        with pytest.raises(ValueError):
            key_value(operation, text, key)
    assert [as_value(x) for x in ("1.10", " true ", '{"a":1}', "007", "NaN", "", 'say "hi"')] == ["1.10", "true", '{"a":1}', '"007"', '"NaN"', '""', '"say \\"hi\\""']


def test_json_nodes_checks():
    def errors(node, *links, value="", **params):
        g = graph({"c": ("cron", "0 9 * * *"), "e": ("cron", "0 8 * * *"), "l": ("agent", "echo"), "p": ("prompt", "k"), "v": (node, value), "a": ("agent", "echo")}, "v>a", *links)
        found = Graph.model_validate(with_params(g, "v", **params))
        return structure_errors(found) or [e["text"] for e in activation_errors(found) if e["node"] == "v" or e["node"] == "p" and any("p>" in link for link in links)]
    assert not errors("keyvalue", "c>v", value="get", key="k") and not errors("keyvalue", "c>v", "p>v@key", "p>v@value", value="set")
    assert errors("keyvalue", "c>v", value="get") == ["Missing key."]
    assert "cable cannot go" in errors("keyvalue", "c>v", "p>v@value", value="get", key="k")[0]
    assert errors("keyvalue", "c>v", value="x", key="k") == ["Choose an operation."]
    assert errors("keyvalue", "p>v@key", value="get")[0] == "Input not connected."
    assert errors("keyvalue", "c>v", "e>l", "l>v@key", value="get") == ["Trigger and data never come from the same start."]
    assert not errors("bool", "c>v", "p>v@value")
    assert errors("bool", "c>v") == ["Missing data."] and errors("bool", "p>v@value")[0] == "Input not connected."
    assert not errors("tojson", "c>v@value1", "p>v@value3", value="1,3", key1="a", key3="b")
    assert errors("tojson", "p>v@value1", value="1", key1="a") == ["Nothing starts it."]
    assert errors("tojson", value="1", key1="a") == ["Input not connected."]
    assert errors("tojson", "c>v@value1", value="1,2", key1="a") == ["Missing key."]
    assert errors("tojson", "c>v@value1", "p>v@value1", value="1", key1="a") == ["A key or a value takes a single cable."]
    assert "cable cannot go" in errors("tojson", "c>v@value2", value="1", key1="a")[0]
    assert errors("tojson", "c>v@value1", value="1,1", key1="a") == ["Add a key."]


def test_to_json(client, monkeypatch):
    """One object once everything has arrived: values that take their time, data nothing starts, typed texts."""
    fast, slow, last = agent(), agent(), agent()
    monkeypatch.setattr(monitoring, "metric", lambda query: '{"name": "Ana", "age": 30}')
    w = save(client, with_params(graph(
        {"s": ("signal", "github.issue"), "a": ("agent", fast), "b": ("agent", slow), "h": ("metric", "up"), "p": ("prompt", "wired"), "j": ("tojson", "1,2,4,5"), "z": ("agent", last)},
        "s>a", "s>b", "a>j@value1", "b>j@value2", "h>j@value4", "p>j@key4", "j>z"), "j", key1="n", key2="text", key5="issue_{{number}}", value5="{{title}}")).json()
    assert w["enabled"]
    announce(client, "github.issue", {"issue": {"number": 7, "title": "Broken", "body": "x"}})
    finish(client, id=received(fast)[0][1], result="1.10")
    time.sleep(0.5)
    assert last not in REQUESTS
    finish(client, id=received(slow)[0][1], result='say "hi"')
    assert received(last)[0][0] == '{"n": 1.10, "text": "say \\"hi\\"", "wired": {"name": "Ana", "age": 30}, "issue_7": "Broken"}'
    time.sleep(0.5)
    assert len(REQUESTS[last]) == 1


def test_a_pair_that_will_not_come_is_left_out(client):
    name = agent()
    g = graph({"s": ("signal", "github.issue"), "k": ("filter", "never"), "l": ("agent", "echo"), "j": ("tojson", "1,2"), "a": ("agent", name)},
              "s>k", "k>l", "l>j@value1", "s>j@value2", "j>a")
    save(client, with_params(with_params(g, "k", field="text"), "j", key1="gone", key2="body"))
    announce(client, "github.issue", {"issue": {"number": 8, "body": "here"}})
    assert received(name)[0][0] == '{"body": "here"}'


def test_key_value_in_a_run(client):
    def run(data, operation, status, *links, nodes=(), **params):
        g = graph({"p": ("prompt", data), "l": ("agent", "echo"), "v": ("keyvalue", operation), "a": ("agent", "echo"), **dict(nodes)}, "p>l", "l>v", "v>a", *links)
        w = save(client, with_params(g, "v", **params), False).json()
        start(client, w, "p")
        [found] = runs(client, w, status=status)
        return {s["node_id"]: s for s in found["steps"]}, found
    data = '{"client": {"name": "Ana"}}'
    steps, found = run(data, "get", "done", key="client.name")
    assert outputs(client, found)[-1] == "Ana"
    steps, _ = run(data, "get", "done", key="nope")
    assert steps["v"]["status"] == "skipped" and "a" not in steps
    steps, _ = run("plain", "get", "failed", key="x")
    assert steps["v"]["error"] == "This data is not JSON."
    steps, _ = run(data, "get", "failed", key="{{unknown}}")
    assert "{{unknown}}" in steps["v"]["error"]
    _, found = run(data, "set", "done", "k>v@key", "p>m", "m>v@value", nodes={"k": ("prompt", "copy"), "m": ("agent", "echo")}.items())
    text = next(client.get(f"/api/runs/{found['id']}/steps/a").json()["output"] for _ in [0])
    assert json.loads(text) == {"client": {"name": "Ana"}, "copy": {"client": {"name": "Ana"}}}


def test_conditions_and_calculations():
    for condition, found, wanted in (("is", " Mars", "mars "), ("is", "1.0", "1"), ("is-not", "a,b", "a"), ("contains", "xAy", "a"), ("contains-not", "x", "a"),
                                     ("greater", "10", "9"), ("less", "-1", "0.5"), ("empty", " \n", ""), ("empty-not", "0", "")):
        assert meets(condition, found, wanted) and not meets(condition.removesuffix("-not") if condition.endswith("-not") else condition + "-not", found, wanted)
    assert meets("is", "a, b|c", "B", items=True)
    for a, operation, b, found in (("0.1", "add", "0.2", "0.3"), ("1", "subtract", "3", "-2"), ("1e3", "multiply", "2", "2000"), ("42", "divide", "200", "0.21"), ("1", "divide", "3", "0.333333333333333"),
                                   ("2.5", "round", "", "3"), ("2.345", "round", "2", "2.35"), ("-0.1", "round", "0", "0"), (" 3\n", "min", "2", "2"), ("3", "max", "2", "3"),
                                   ("12345678901234567890", "add", "1", "12345678901234567891")):
        assert calculate(operation, a, b) == found, (a, operation, b)
    for a, operation, b in (("x", "add", "1"), ("", "add", "1"), ("1", "divide", "0"), ("NaN", "add", "1"), ("1e999999999", "add", "1"), ("1", "round", "1.5"), ("1", "round", "99")):
        with pytest.raises(ValueError):
            calculate(operation, a, b)


def test_if(client):
    """One side in each run; what joins both sides again does not wait for the other."""
    yes, no, last = agent(), agent(), agent()
    g = graph({"s": ("signal", "github.issue"), "i": ("if", "greater"), "p": ("prompt", "10"), "y": ("agent", yes), "n": ("agent", no),
               "z": ("agent", "echo"), "q": ("prompt", "Sum up"), "u": ("union", ""), "o": ("tojson", "1,2"), "a": ("agent", last)},
              "s>i", "p>i@value", "i:true>y", "i:false>n", "y>z", "n>z", "s>u@trigger", "z>u@aggregate", "q>u@aggregate", "u>a", "i:true>o@value1", "i:false>o@value2", "o>a")
    w = save(client, with_params(with_params(g, "i", field="number"), "o", key1="yes", key2="no"))
    assert w.status_code == 200, w.text
    announce(client, "github.issue", {"issue": {"number": 11, "body": "eleven"}})
    [(text, job)] = received(yes)
    assert text == "eleven" and no not in REQUESTS
    until(lambda: len(REQUESTS.get(last, [])) == 1)
    assert REQUESTS[last][0]["text"] == '{"yes": "eleven"}'
    time.sleep(0.3)
    assert len(REQUESTS[last]) == 1, "the union still waits"
    finish(client, id=job, result="from yes")
    assert "from yes" in received(last, 2)[1][0]
    announce(client, "github.issue", {"issue": {"number": 9, "body": "nine"}})
    finish(client, id=received(no)[0][1], result="from no")
    assert "from no" in received(last, 4)[3][0] and len(REQUESTS[yes]) == 1


def test_if_and_math_in_a_run(client):
    def run(data, status="done", **params):
        g = graph({"p": ("prompt", data), "l": ("agent", "echo"), "m": ("math", "divide"), "i": ("if", "greater"), "a": ("agent", "echo")}, "p>l", "l>m", "m>i", "i:true>a")
        w = save(client, with_params(with_params(g, "m", value="200"), "i", value="0.1"), False).json()
        start(client, w, "p")
        [found] = runs(client, w, status=status)
        return {s["node_id"]: s for s in found["steps"]}, outputs(client, found)
    assert run("42")[1][-1] == "0.21"
    steps, _ = run("2")
    assert steps["i"]["status"] == "skipped" and "a" not in steps
    assert "not a number" in run("many", "failed")[0]["m"]["error"]


def test_button_text_and_integer(client):
    g = graph({"b": ("button", ""), "t": ("text", "a title"), "n": ("integer", "3"), "p": ("prompt", "Do it"), "u": ("union", ""), "z": ("preview", "")}, "b>u@trigger", "t>u@aggregate", "n>u@aggregate", "p>u@aggregate", "u>z")
    w = save(client, g).json()  # turned on: it waits for a click
    assert not db.query("SELECT 1 FROM triggers WHERE workflow_id = %s", w["id"])
    start(client, w, "b")
    [run] = runs(client, w, status="done")
    assert outputs(client, run)[-1] == "Do it\na title\n3"
    check = lambda value: value_error(Node(id="n", type="integer", value=value))
    assert check("-12") is None and check("0") is None and check("1.5") == check("") == check("x") == "Type a whole number."


def test_bool_says_whether_there_is_something():
    assert [holds_something(x) for x in (None, "", " \n", "null", "[]", " [ ] ", "{}")] == [False] * 7
    assert [holds_something(x) for x in ("false", "0", "text", "[0]", '{"a": null}', "NaN")] == [True] * 6


def test_bool_in_a_run(client):
    """An agent answers; two keys of its answer, each with its bool, are added."""
    def run(data, *links):
        g = graph({"p": ("prompt", data), "l": ("agent", "echo"), "k": ("keyvalue", "get"), "o": ("keyvalue", "get"), "x": ("bool", ""), "y": ("bool", ""), "m": ("math", "add"), "z": ("preview", "")},
                  "p>l", "l>k", "l>o", "l>x", "k>x@value", "l>y", "o>y@value", "x>m", "y>m@value", "m>z")
        w = save(client, with_params(with_params(g, "k", key="new"), "o", key="plan"), False).json()
        start(client, w, "p")
        [found] = runs(client, w, status="done")
        given = dict(zip([s["node_id"] for s in found["steps"]], outputs(client, found)))
        return given["x"], given["y"], given["z"]
    assert run('{"new": ["a"], "plan": false}') == ("1", "1", "2")
    assert run('{"new": null, "plan": [1]}') == ("0", "1", "1")  # the first key stopped its branch: nothing comes
    assert run('{"new": [], "plan": {}}') == ("0", "0", "0")


def test_bool_waits_for_data_still_on_its_way(client):
    g = graph({"c": ("cron", "0 9 * * *"), "l": ("agent", "echo"), "b": ("bool", ""), "z": ("preview", "")}, "c>l", "c>b", "l>b@value", "b>z")
    w = save(client, g, False).json()
    start(client, w, "c")
    [run] = runs(client, w, status="done")
    assert outputs(client, run)[-1] == "1"


def test_a_filter_becomes_an_if(client):
    old = {"nodes": [{"id": "s", "type": "signal", "value": "github.issue"}, {"id": "k", "type": "filter", "value": "ana", "params": {"field": "author"}, "off": True},
                     {"id": "l", "type": "filter", "value": "x", "params": {"field": "text"}}, {"id": "a", "type": "agent", "value": "echo"}],
           "edges": [{"source": "s", "target": "k"}, {"source": "k", "target": "l"}, {"source": "l", "target": "a"}]}
    w = client.post("/api/workflows", json={"name": "Old"}).json()
    db.query("UPDATE workflows SET graph = %s WHERE id = %s", json.dumps(old), w["id"])
    engine.upgrade()
    found = client.get(f"/api/workflows/{w['id']}").json()["graph"]
    assert found["nodes"][1:3] == [{"id": "k", "type": "if", "value": "is", "params": {"field": "author", "value": "ana"}, "off": True},
                                   {"id": "l", "type": "if", "value": "contains", "params": {"value": "x"}}]
    assert [e.get("output") for e in found["edges"]] == [None, "true", "true"]


def test_text(client):
    """What each node of the family gives, its settings typed or brought by a cable."""
    def given(kind, how, text, **values):
        return rework(kind, how, text, values)
    assert [given("split", how, "a;b;c", separator=";", number="2") for how in ("first", "last", "number", "all")] == ["a", "c", "b", '["a", "b", "c"]']
    assert given("split", "number", "a", separator=";", number="2") is None
    assert [given("strip", how, " \n a ", characters="") for how in ("both", "start", "end")] == ["a", "a ", " \n a"] and given("strip", "both", "--a-", characters="-") == "a"
    assert given("replace", "", "12,50", find=",", **{"with": "."}) == "12.50" and given("replace", "", "a b", find=" ", **{"with": ""}) == "ab"
    assert [given("contains", how, "An ERROR", find="error") for how in ("", "case")] == ["true", "false"] and given("count", "", "Aa, a", find="a") == "3"
    assert [given("length", how, "one two\nthree") for how in ("characters", "words", "lines")] == ["13", "3", "2"]
    for wrong in (dict(kind="split", how="number", text="a", separator=";", number="0"), dict(kind="count", how="", text="a", find=""), dict(kind="replace", how="", text="a" * 900_000, find="a", **{"with": "b" * 900})):
        with pytest.raises(ValueError):
            given(wrong.pop("kind"), wrong.pop("how"), wrong.pop("text"), **wrong)

    g = graph({"c": ("cron", "0 9 * * *"), "p": ("prompt", "x\nAna, Lyon"), "s": ("split", "last"), "r": ("replace", ""), "w": ("prompt", " /"), "n": ("length", "characters"), "z": ("preview", "")},
              "c>p", "p>s", "s>r", "w>r@with", "r>n", "n>z")
    assert {"Missing separator.", "Missing text to find."} <= {e["text"] for e in save(client, g).json()["detail"]["errors"]}
    w = save(client, with_params(with_params(g, "s", separator="\\n"), "r", find=","))
    assert w.status_code == 200, w.text
    start(client, w.json(), "c")
    [run] = runs(client, w.json(), status="done")
    assert dict(zip([s["node_id"] for s in run["steps"]], outputs(client, run))) == {"s": "Ana, Lyon", "r": "Ana / Lyon", "n": "10", "z": "10"}


def test_conditions_on_a_type():
    for condition, yes, no in (("number", ["42", " -3.5 ", "0"], ["", "12,50", "Ana"]), ("digits", ["0042"], ["-1", "4 2", ""]), ("letters", ["Zoé"], ["a1", "a b", ""]),
                               ("alphanumeric", ["Zoé12"], ["a-1", ""]), ("ascii", ["a b!"], ["é", ""]), ("json", ['{"A": 1}', "[]"], ["42", "{", ""])):
        assert [meets(condition, text, "") for text in yes + no] == [True] * len(yes) + [False] * len(no), condition


def test_for_each_and_collect(client):
    cron = ("cron", "0 9 * * *")
    def last(g):
        w = save(client, g)
        assert w.status_code == 200, w.text
        start(client, w.json(), "c")
        assert until(lambda: client.get(f"/api/workflows/{w.json()['id']}/runs").json()[0]["status"] != "running")
        run = client.get(f"/api/workflows/{w.json()['id']}/runs").json()[0]
        return run["status"], [(s["node_id"], o) for s, o in zip(run["steps"], outputs(client, run)) if s["node_id"] in ("k", "z", "o", "x") and s["status"] == "done"]
    # Only the numbers, in order; the others are left out.
    nodes = {"c": cron, "p": ("prompt", "Ana;42;Lyon;0042;7"), "s": ("split", "all"), "e": ("foreach", "20"), "i": ("if", "number"), "k": ("collect", "items"), "z": ("preview", "")}
    links = ["c>p", "p>s", "s>e", "e>i", "i:true>k", "k>z"]
    g = lambda: with_params(graph(nodes, *links), "s", separator=";")
    assert last(g()) == ("done", [("k", '[42, "0042", 7]'), ("z", '[42, "0042", 7]')])
    assert last(with_params(g(), "k", format="text")) == ("done", [("k", "42\n0042\n7"), ("z", "42\n0042\n7")])
    # Nothing is left: nothing follows. Too many: nothing starts.
    nodes["p"] = ("prompt", "Ana;Lyon")
    assert last(g()) == ("done", [])
    nodes["p"], nodes["e"] = ("prompt", "1;2;3"), ("foreach", "2")
    assert last(g()) == ("failed", [])
    # Each item keeps its own data: 2 cables that meet, an object by item, an agent that answers in any order.
    name = agent()
    assert last(with_params(with_params(graph({"c": cron, "p": ("prompt", "[1, 2, 3]"), "e": ("foreach", "20"), "a": ("math", "add"), "m": ("math", "multiply"), "o": ("tojson", "1,2"), "k": ("collect", "items"), "z": ("preview", "")},
                      "c>p", "p>e", "e>a", "e>m", "a>m@value", "e>o@value1", "m>o@value2", "o>k", "k>z"), "a", value="10"), "o", key1="n", key2="r"))[1][-1] == (
        "z", '[{"n": 1, "r": 11}, {"n": 2, "r": 24}, {"n": 3, "r": 39}]')
    w = save(client, graph({"c": cron, "p": ("prompt", '["x", "y", "z"]'), "e": ("foreach", "20"), "a": ("agent", name), "k": ("collect", "items"), "v": ("preview", "")},
                           "c>p", "p>e", "e>a", "a>k", "k>v")).json()
    start(client, w, "c")
    ids = dict(received(name, 3))
    finish(client, id=ids["z"], result="Z")
    finish(client, id=ids["x"], error="busy")
    finish(client, id=ids["y"], result="Y")
    [run] = runs(client, w, status="failed")
    assert not any(s["node_id"] == "v" for s in run["steps"]), "an item that failed is not left out"
    finish(client, id=ids["x"], result="X")  # it answers after all
    [run] = runs(client, w, status="done")
    assert outputs(client, run)[-1] == '["X", "Y", "Z"]'
    # A list of lists: each Collect comes out of one For Each.
    assert last(graph({"c": cron, "p": ("prompt", "[[1, 2], [3]]"), "e": ("foreach", "20"), "f": ("foreach", "20"), "k": ("collect", "items"), "z": ("collect", "items"), "x": ("preview", "")},
                      "c>p", "p>e", "e>f", "f>k", "k>z", "z>x"))[1] == [("k", "[1, 2]"), ("k", "[3]"), ("z", "[[1, 2], [3]]"), ("x", "[[1, 2], [3]]")]


def test_preview(client):
    """A workflow may lead only to a preview, which lets the data go on."""
    w = save(client, graph({"c": ("cron", "0 9 * * *"), "p": ("prompt", '{"a": 1}'), "v": ("preview", ""), "o": ("tojson", "1"), "z": ("preview", "")}, "c>p", "p>v", "v>o@value1", "o>z"))
    assert "Missing key" in w.text
    g = with_params(graph({"c": ("cron", "0 9 * * *"), "p": ("prompt", '{"a": 1}'), "v": ("preview", ""), "o": ("tojson", "1"), "z": ("preview", "")}, "c>p", "p>v", "v>o@value1", "o>z"), "o", key1="k")
    w = save(client, g)
    assert w.status_code == 200, w.text
    start(client, w.json(), "c")
    [run] = runs(client, w.json(), status="done")
    assert [(s["node_id"], o) for s, o in zip(run["steps"], outputs(client, run))] == [("v", '{"a": 1}'), ("o", '{"k": {"a": 1}}'), ("z", '{"k": {"a": 1}}')]
    assert "Input not connected." in save(client, graph({"v": ("preview", "")})).text


needs_kafka = pytest.mark.skipif(not os.environ.get("KAFKA_BOOTSTRAP"), reason="no Kafka")


def read(topic, wanted=lambda _: True):
    from confluent_kafka import Consumer

    from tisserin import kafka
    consumer = Consumer({**kafka.servers(), "group.id": uuid.uuid4().hex, "auto.offset.reset": "earliest"})
    consumer.subscribe([topic])
    try:
        return until(lambda: (m := consumer.poll(0.5)) and not m.error() and wanted(found := json.loads(m.value())) and found, 30)
    finally:
        consumer.close()


@needs_kafka
def test_kafka(client):
    from tisserin import kafka
    w = save(client, graph({"s": ("signal", "shop.order"), "a": ("agent", "queue"), "b": ("agent", "echo")}, "s>a", "a>b")).json()
    kafka.create_topics(["tisserin.signals.shop.order", "tisserin.finished"])
    for bad in ([], {}, "text"):
        kafka.send("tisserin.finished", bad)
    kafka.send("tisserin.signals.shop.order", {"text": "one order"})
    runs(client, w)
    request = read("queue", lambda found: found["text"] == "one order")
    assert request["agent"] == "queue"
    kafka.send("tisserin.finished", {"id": request["id"], "result": "shipped"})
    assert outputs(client, runs(client, w, status="done")[0])[1] == "shipped"


@needs_kafka
def test_a_tool_keeps_its_own_words(client):
    from tisserin import kafka
    w = save(client, graph({"g": ("alert", "folder:kitchen"), "a": ("agent", "office")}, "g:firing>a")).json()
    kafka.create_topics(["tisserin.signals.grafana.alert"])
    kafka.send("tisserin.signals.grafana.alert", {"id": uuid.uuid4().hex, "text": "too hot", "status": "firing", "rule": "oven", "title": "Oven",
                                                  "domain": "kitchen", "severity": "critical", "labels": {"host": "mars"}})
    [run] = runs(client, w)
    request = read("office", lambda found: found["origin"].startswith(run["id"]))
    assert request == {"agent": "office", "prompt": "too hot", "origin": f"{run['id']}:a", "level": "low"}
    assert db.one("SELECT context FROM runs WHERE id = %s", run["id"])["context"]["host"] == "mars"
    kafka.send("office-finished", {"origin": request["origin"], "session": "s1", "status": "done", "result": "cooler"})
    [step] = runs(client, w, status="done")[0]["steps"]
    assert step["url"] == "https://office/s1"


def produce(topic, value, partition=0):
    from confluent_kafka import Producer

    from tisserin import kafka
    producer = Producer(kafka.servers())
    producer.produce(topic, value if isinstance(value, bytes | None) else json.dumps(value).encode(), partition=partition)
    assert not producer.flush(10)


def followed(topic="bank.events", yes=True):
    until(lambda: bool(db.query("SELECT 1 FROM places WHERE topic = %s", topic)) == yes)


@needs_kafka
def test_kafka_node(client):
    """Each node reads its own fields; what the topic held before, or receives while nothing reads it, starts nothing."""
    g = with_params(graph({"k": ("kafka", "bank.events"), "f": ("filter", "20"), "a": ("agent", "echo")}, "k>f", "f>a"), "k", amount="payment.amount", text="payment.label")
    paid = save(client, with_params(g, "f", field="amount")).json()
    audit = save(client, graph({"k": ("kafka", "bank.events"), "a": ("agent", "echo")}, "k>a")).json()
    followed()
    time.sleep(1.5)
    produce("bank.events", {"payment": {"amount": 20, "label": "new"}}, 1)
    [run] = runs(client, paid, status="done")
    assert outputs(client, run)[-1] == "new" and json.loads(outputs(client, runs(client, audit, 1, "done")[0])[0]) == {"payment": {"amount": 20, "label": "new"}}
    assert db.one("SELECT context FROM runs WHERE id = %s", run["id"])["context"]["amount"] == "20"
    for value in (b"plain \xff text", b'{"text": "a\\u0000b \\ud800"}', b"[" * 100_000, None):
        produce("bank.events", value)
    assert {"plain \ufffd text", "ab ?"} <= {outputs(client, r)[0] for r in runs(client, audit, 5, "done")}
    assert len(runs(client, paid)) == 1

    def switch(w, enabled):
        now = client.get(f"/api/workflows/{w['id']}").json()
        assert client.put(f"/api/workflows/{w['id']}", json={"name": "W", "version": now["version"], "enabled": enabled, "graph": now["graph"]}).status_code == 200
    switch(paid, False), switch(audit, False)
    followed(yes=False)
    produce("bank.events", {"text": "nobody"})
    switch(audit, True)
    followed()
    time.sleep(1.5)
    produce("bank.events", {"text": "back"})
    assert "nobody" not in {outputs(client, r)[0] for r in runs(client, audit, 6, "done")}


@needs_kafka
def test_a_message_read_twice_starts_one_run(client):
    w = save(client, graph({"k": ("kafka", "bank.empty"), "a": ("agent", "echo")}, "k>a")).json()
    followed("bank.empty")
    for _ in range(2):
        triggers.topic("bank.empty", 0, 100, {"text": "once"})
    assert len(runs(client, w, status="done")) == 1


@needs_kafka
def test_topics_in_the_editor(client):
    from tisserin import kafka
    kafka.create_topics(["bank.look"])
    names = client.get("/api/topics").json()
    assert "bank.look" in names and not any(n.startswith("__") for n in names) and client.get("/api/config").json()["kafka"]
    assert client.get("/api/topics/bank.look").json() == {}
    w = save(client, with_params(graph({"k": ("kafka", "bank.look"), "a": ("agent", "echo")}, "k>a"), "k", text="label"), False).json()
    assert "No message" in client.post(f"/api/workflows/{w['id']}/runs", json={"node": "k"}).text
    for label in ("one", "two"):
        produce("bank.look", {"label": label})
    assert client.get("/api/topics/bank.look").json() == {"message": {"label": "two"}}
    start(client, w, "k")
    assert outputs(client, runs(client, w, status="done")[0]) == ["two"]
    assert client.get("/api/topics/missing").status_code == 502 and "missing" not in client.get("/api/topics").json()


def test_kafka_node_checks(monkeypatch):
    monkeypatch.setattr(config, "KAFKA", "x")
    assert value_error(Node(id="k", type="kafka", value="a.b-c", params={"number": "order.id", "text": "label"})) is None
    for value, params in (("", {}), ("a b", {}), ("a", {"id": "x"}), ("a", {"at": "x"}), ("a", {"a b": "x"}), ("a", {"b": " "})):
        assert value_error(Node(id="k", type="kafka", value=value, params=params)), (value, params)
    monkeypatch.setattr(config, "KAFKA", "")
    assert value_error(Node(id="k", type="kafka", value="a"))


@needs_kafka
def test_a_message_too_long_for_kafka_stops_only_its_run(client):
    w = save(client, graph({"p": ("prompt", "x"), "l": ("agent", "echo"), "a": ("agent", "queue")}, "l>a"), False).json()
    with db.pool.connection() as conn:
        run_id = engine.start_run(conn, w["id"], w["graph"], "l", output='"' * 600_000)  # twice as long in JSON
    until(lambda: db.query("SELECT 1 FROM runs WHERE id = %s AND status = 'failed'", run_id))
    assert "too large" in db.one("SELECT error FROM steps WHERE run_id = %s AND node_id = 'a'", run_id)["error"]


def test_a_tool_that_restarts_is_asked_again(client, monkeypatch):
    monkeypatch.setattr(queues, "RETRY_EVERY", "0 seconds")
    answers = iter([(503, "starting"), (503, "starting"), (200, "ready")])
    server, url = serve(lambda *_: next(answers))
    config.AGENTS["waking"] = Target("http", url=url)
    config.AGENTS["gone"] = Target("http", url="http://127.0.0.1:1")
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", "waking")}, "p>a"), False).json()
    start(client, w, "p")
    assert outputs(client, runs(client, w, status="done")[0]) == ["ready"]
    server.shutdown()
    w = save(client, graph({"p": ("prompt", "x"), "a": ("agent", "gone")}, "p>a"), False).json()
    start(client, w, "p")
    until(lambda: db.query("SELECT 1 FROM tasks WHERE first_at < now() - interval '1 second' AND run_id = %s", runs(client, w)[0]["id"]))
    [seen] = client.get(f"/api/workflows/{w['id']}/runs").json()[0]["steps"]  # why it waits is said before it fails
    assert "refused" in seen["retrying"] and seen["status"] in ("queued", "sent") and not seen["error"]
    monkeypatch.setattr(queues, "RETRY_FOR", "0 seconds")
    assert "refused" in runs(client, w, status="failed")[0]["steps"][0]["error"]


def test_import(client):
    graph = {"nodes": [{"id": "p", "type": "prompt", "value": "Hi"}, {"id": "a", "type": "agent", "value": "elsewhere"}], "edges": [{"source": "p", "target": "a"}]}
    made = client.post("/api/workflows", json={"name": "Copy", "graph": graph, "layout": {"p": {"x": 5}, "gone": {"x": 1}}, "enabled": True}).json()
    assert made["graph"] == graph and not made["enabled"] and list(made["layout"]) == ["p"]
    graph["edges"].append({"source": "a", "target": "gone"})
    assert client.post("/api/workflows", json={"name": "Copy", "graph": graph}).status_code == 400


def test_every_engine_thread_can_count_its_try():
    """A thread that deals holds a connection and needs a second one for an instant: one must always be left."""
    threads = sum(thread.name == "deal" for thread in engine.Engine().threads)
    assert 0 < threads < db.pool.max_size


def shared_schema(**keys):
    return json.dumps({"type": "object", "properties": {k: {"type": "string"} if v is None else {"type": "array", "items": json.loads(shared_schema(**v))} for k, v in keys.items()}})


def test_a_shared_prompt_changes_in_all_its_workflows(client):
    name, asked = f"repair_{uuid.uuid4().hex[:8]}", agent()
    url = f"/api/prompts/{name}"
    assert client.put(url, json={"content": " "}).status_code == 422
    assert client.put(url, json={"content": "Find the cause"}).json() == [] and client.put(url, json={"content": "Other"}).status_code == 409
    using = with_params(graph({"b": ("button", ""), "p": ("prompt", "old copy"), "q": ("prompt", "Mine"), "a": ("agent", asked)}, "b>p", "b>q", "p>a", "q>a"), "p", prompt=name)
    w = save(client, using, name="Uses it").json()
    texts = lambda: {n["id"]: n.get("value", "") for n in client.get(f"/api/workflows/{w['id']}").json()["graph"]["nodes"]}  # noqa: E731
    assert texts() == {"b": "", "p": "Find the cause", "q": "Mine", "a": asked}
    held = with_params(graph({"i": ("input", ""), "p": ("prompt", "x"), "a": ("agent", "echo"), "o": ("output", "")}, "i>p", "p>a", "a>o"), "p", prompt=name)
    number = group(client, "Repairs", held)
    [done] = client.put(url, json={"content": "Find the cause, then repair", "version": 1}).json()
    assert (done["name"], done["renamed"], done["broken"]) == ("Uses it", [], []) and texts()["p"] == "Find the cause, then repair" and texts()["q"] == "Mine"
    assert "Find the cause, then repair" in json.dumps(next(g for g in client.get("/api/groups").json() if g["id"] == number)["graph"])
    assert next(p for p in client.get("/api/prompts").json() if p["name"] == name)["workflows"] == ["Uses it", "Repairs"]
    assert name not in json.dumps(client.get("/api/schemas").json()) and client.delete(url).status_code == 409
    change = next(c for c in client.get("/api/changes").json() if c["name"] == name and not c["current"])
    assert change["about"] == "Prompts" and client.get(f"/api/changes/{change['id']}/content").json() == {"name": name, "content": "Find the cause"}
    client.delete(f"/api/workflows/{w['id']}"), client.delete(f"/api/groups/{number}")
    assert client.delete(url).status_code == 204


def test_a_shared_schema_changes_in_all_its_workflows(client):
    name, old = f"plan_{uuid.uuid4().hex[:8]}", shared_schema(new=None, tasks={"title": None, "end": None})
    url = f"/api/schemas/{name}"
    assert client.put(url, json={"content": old}).json() == []
    assert client.put(url, json={"content": old}).status_code == 409  # the name is taken
    nodes = {"c": ("cron", "0 9 * * *"), "p": ("prompt", "Go"), "s": ("schema", "{}"), "u": ("union", ""), "a": ("agent", agent()), "x": ("strip", "both"),
             "l": ("keyvalue", "get"), "e": ("foreach", ""), "t": ("keyvalue", "get"), "d": ("keyvalue", "get"), "o": ("keyvalue", "get"), "v": ("preview", "")}
    g = graph(nodes, "c>p", "p>u@trigger", "s>u@aggregate", "u>a", "a>x", "x>l", "x>o", "l>e", "e>t", "e>d", "t>v", "d>v", "o>v")
    for node, params in {"s": {"schema": name}, "l": {"key": "tasks"}, "t": {"key": "title"}, "d": {"key": "end"}, "o": {"key": "tasks.0.end"}}.items():
        with_params(g, node, **params)
    w = save(client, g, name="Uses it").json()
    of = lambda w, node: next(n for n in w["graph"]["nodes"] if n["id"] == node)  # noqa: E731
    assert w["enabled"] and of(w, "s")["value"] == old  # what is shared, not what the editor sent
    new = {"content": shared_schema(new=None, jobs={"title": None, "end_date": None}), "version": 1, "renamed": [{"path": ["tasks"], "name": "jobs"}, {"path": ["tasks", "end"], "name": "end_date"}]}
    [seen] = client.post(f"{url}/check", json=new).json()
    assert (sorted(seen["renamed"]), seen["broken"]) == (["end_date", "jobs", "jobs.0.end_date"], []) and client.get(f"/api/workflows/{w['id']}").json() == w
    [done] = client.put(url, json=new).json()
    after = client.get(f"/api/workflows/{w['id']}").json()
    assert done == seen and after["version"] == done["version"] == w["version"] + 1 and after["enabled"]
    assert [of(after, n)["params"]["key"] for n in "ltdo"] == ["jobs", "title", "end_date", "jobs.0.end_date"] and of(after, "s")["value"] == new["content"]
    assert client.put(url, json=new).status_code == 409  # saved since
    # A key taken away: said, and the version of the workflow does not change when nothing else does.
    gone = {"content": shared_schema(new=None, jobs={"title": None}), "version": 2}
    [seen] = client.put(url, json=gone).json()
    assert (sorted(seen["broken"]), seen["renamed"], seen["version"]) == (["end_date", "jobs.0.end_date"], [], after["version"])
    assert client.put(url, json={"content": "{}", "version": 3}).status_code == 422
    assert client.delete(url).status_code == 409
    client.delete(f"/api/workflows/{w['id']}")
    assert client.delete(url).status_code == 204 and name not in [s["name"] for s in client.get("/api/schemas").json()]
    # From elsewhere: the schema is kept, without its name.
    made = client.post("/api/workflows", json={"name": "Imported", "graph": with_params(graph({"s": ("schema", old)}), "s", schema=name)}).json()
    assert of(made, "s") == {"id": "s", "type": "schema", "value": old}
    assert [c["content"] for c in db.query("SELECT content FROM changes WHERE name = %s ORDER BY id", name)] == [old, new["content"], gone["content"], None]


# --- settings ---------------------------------------------------------------------------

@pytest.fixture
def configured(client):
    """What a test changes in the settings is put back."""
    from tisserin import settings
    with db.pool.connection() as conn:
        before = settings.stored(conn)
    yield settings
    with db.pool.connection() as conn:
        after = settings.stored(conn)
    settings.save({name: before.get(name) for name in {*before, *after} if before.get(name) != after.get(name)}, "")


def test_settings_come_from_the_environment_once_and_stay_secret(client, configured):
    found = client.get("/api/settings").json()
    assert found["editable"] and found["agents"]
    rows = db.query("SELECT name, value FROM settings")
    assert "KAFKA_BOOTSTRAP" in {r["name"] for r in rows} and not any("localhost:9092" in (r["value"] or "") for r in rows)
    assert not [r for r in rows if r["name"] in ("DATABASE_URL", "TISSERIN_KEY", "TISSERIN_TOKEN")]
    count = len(db.query("SELECT 1 FROM changes"))
    configured.Settings().begin()
    assert len(db.query("SELECT 1 FROM changes")) == count


def test_the_name_of_the_alert_trigger_is_reserved(client, configured, monkeypatch):
    put = lambda name: client.put(f"/api/settings/signals/{name}", json={"name": "", "fields": "title", "new": True})  # noqa: E731
    assert put("grafana.webhook").status_code == 204 and "grafana.webhook" in config.SIGNALS
    monkeypatch.setattr(configured, "everything", lambda: {})  # an installation that did not declare it
    refused = put("grafana.alert")
    assert refused.status_code == 422 and "reserved" in refused.text


def test_an_agent_is_added_changed_and_removed_from_the_page(client, configured):
    agent = {"name": "Night guard", "by": "http", "url": "https://agents.example/run", "headers": [{"name": "Authorization", "value": "Bearer s3cret"}], "new": True}
    assert client.put("/api/settings/agents/night-guard", json=agent).status_code == 204
    assert config.AGENTS["night-guard"].headers == {"Authorization": "Bearer s3cret"}
    assert {"slug": "night-guard", "name": "Night guard"} in client.get("/api/config").json()["agents"]
    answer = client.get("/api/settings")
    assert "s3cret" not in answer.text and "s3cret" not in client.get("/api/changes").text
    assert next(a for a in answer.json()["agents"] if a["slug"] == "night-guard")["headers"] == ["Authorization"]
    assert client.put("/api/settings/agents/night-guard", json=agent).status_code == 422  # taken
    kept = {**agent, "new": False, "headers": [{"name": "Authorization"}]}
    assert client.put("/api/settings/agents/night-guard", json={**kept, "url": "https://agents.example/other"}).status_code == 204
    assert config.AGENTS["night-guard"].headers == {"Authorization": "Bearer s3cret"}
    assert client.put("/api/settings/agents/night-guard", json={**kept, "url": "https://elsewhere.example/run"}).status_code == 422
    for wrong in ("claude -p", "ftp://x", "https://a.example | X: y"):
        assert client.put("/api/settings/agents/night-guard", json={**kept, "url": wrong}).status_code == 422
    assert client.delete("/api/settings/agents/night-guard").status_code == 204 and "night-guard" not in config.AGENTS
    configured.Settings().begin()
    assert "night-guard" not in config.AGENTS


def test_an_agent_in_use_is_not_removed(client, configured):
    slug = "kept-one"
    client.put(f"/api/settings/agents/{slug}", json={"url": "https://agents.example/run", "new": True})
    db.query("INSERT INTO workflows (name, graph) VALUES ('Uses it', %s) RETURNING id", Jsonb({"nodes": [{"id": "a", "type": "agent", "value": slug}], "edges": []}))
    try:
        answer = client.delete(f"/api/settings/agents/{slug}")
        assert answer.status_code == 409 and "Uses it" in answer.text
    finally:
        db.query("DELETE FROM workflows WHERE name = 'Uses it' RETURNING id")


@pytest.fixture
def fresh(client, configured, monkeypatch):
    """A new installation: nobody has chosen a password."""
    monkeypatch.setattr(access, "SETUP", True)
    monkeypatch.setattr(config, "WEBHOOK_TOKEN", "")
    monkeypatch.setattr(access.time, "sleep", lambda _: None)
    yield TestClient(web.app, base_url="https://anywhere.example")
    configured.save({configured.PASSWORD: None}, "")


def test_the_first_visit_chooses_the_password(fresh):
    assert fresh.get("/api/language").json()["setup"] and fresh.get("/api/workflows").status_code == 401
    assert fresh.post("/api/signals/shop.order", json={}).status_code == 401
    code = access.setup_code()
    assert fresh.post("/api/setup", json={"code": "AAAA-BBBB-CCCC", "password": "long enough"}).status_code == 422
    assert fresh.post("/api/setup", json={"code": code, "password": "short"}).status_code == 422
    assert fresh.get("/api/workflows").status_code == 401
    assert fresh.post("/api/setup", json={"code": code.lower().replace("-", " "), "password": "long enough"}).status_code == 204
    assert fresh.get("/api/workflows").status_code == 200
    assert fresh.post("/api/setup", json={"code": code, "password": "another one"}).status_code == 409
    other = TestClient(web.app, base_url="https://anywhere.example")
    assert other.get("/api/language").json()["password"] and other.get("/api/workflows").status_code == 401
    assert other.post("/api/login", json={"token": "long enougH"}).status_code == 401
    assert other.post("/api/login", json={"token": "long enough"}).status_code == 204 and other.get("/api/workflows").status_code == 200
    assert fresh.put("/api/access/password", json={"password": "a second one"}).status_code == 204
    assert fresh.get("/api/workflows").status_code == 200 and other.get("/api/workflows").status_code == 401  # signed out
    text = fresh.get("/api/settings").text + fresh.get("/api/changes").text
    assert config.PASSWORD not in text and "a second one" not in text and "a second one" not in str(db.query("SELECT value FROM settings"))
    [old, *_] = [c for c in fresh.get("/api/changes").json() if c["name"] == "TISSERIN_PASSWORD_HASH" and not c["current"]]
    assert old["fixed"] and old["about"] == "Access" and fresh.post(f"/api/changes/{old['id']}/restore").status_code == 404


def test_a_new_password_from_the_terminal(fresh, monkeypatch, capsys):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO("from the terminal\n"))
    main(["password"])
    assert "Saved" in capsys.readouterr().out and fresh.post("/api/login", json={"token": "from the terminal"}).status_code == 204


def test_each_tool_has_its_token(client):
    made = client.post("/api/access/tokens", json={"name": "Shop"}).json()["token"]
    assert client.post("/api/access/tokens", json={"name": "Shop"}).status_code == 422
    send = lambda token: client.post("/api/signals/shop.order", json={}, headers={"authorization": f"Bearer {token}"}).status_code
    [shown] = client.get("/api/settings").json()["access"]["tokens"]
    assert shown["name"] == "Shop" and shown["used_at"] is None and made.endswith(shown["hint"])
    assert send(made) == 202 and send(made + "x") == 401 and client.post(f"/api/signals/shop.order?token={made}", json={}).status_code == 202
    answer = client.get("/api/settings")
    assert answer.json()["access"]["tokens"][0]["used_at"] and made not in answer.text and made not in str(db.query("SELECT * FROM tokens"))
    assert client.delete(f"/api/access/tokens/{shown['id']}").status_code == 204 and send(made) == 401
    assert client.delete(f"/api/access/tokens/{shown['id']}").status_code == 404


def test_a_token_of_a_tool_does_not_open_the_editor(client, monkeypatch):
    made = client.post("/api/access/tokens", json={"name": "Only a tool"}).json()["token"]
    monkeypatch.setattr(config, "TOKEN", "secret")
    assert TestClient(web.app).get("/api/workflows", headers={"authorization": f"Bearer {made}"}).status_code == 401


def test_accounts_are_tried_before_they_are_saved(client, configured, identity, monkeypatch):
    issuer = config.OIDC_ISSUER
    for name in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET"):
        monkeypatch.setattr(config, name, "")
    body = {"issuer": issuer, "client": "tisserin", "secret": "s", "users": "ana"}
    put = lambda **changes: client.put("/api/access/accounts", json=body | changes)
    assert "password first" in put().text  # or a mistake would close the door
    monkeypatch.setitem(os.environ, "TISSERIN_TOKEN", "secret")
    monkeypatch.setattr(config, "TOKEN", "secret")
    client.headers["authorization"] = "Bearer secret"
    try:
        assert "public address first" in put().text
        for wrong in ("ftp://x", "https://", "https://a:b@x.example", "nothing", "https://x.example/?a=1"):
            assert client.put("/api/access/address", json={"address": wrong}).status_code == 422
        assert client.put("/api/access/address", json={"address": "https://tisserin.example/"}).status_code == 204
        assert config.PUBLIC_URL == "https://tisserin.example" and sso.callback() == "https://tisserin.example/api/login/callback"
        assert put(issuer="http://127.0.0.1:1").status_code == 502 and put(users=" ").status_code == 422 and not config.OIDC_ISSUER
        monkeypatch.setattr(identity, "refuses", "invalid_client", raising=False)
        assert put().status_code == 502 and not config.OIDC_ISSUER
        monkeypatch.setattr(identity, "refuses", "invalid_grant")  # the made up code: the client itself is known
        assert client.post("/api/access/accounts/test", json=body).status_code == 204 and not config.OIDC_ISSUER
        assert put().status_code == 204 and config.OIDC_ISSUER == issuer and config.OIDC_USERS == {"ana"}
        assert identity.asked["code"] == "a-code-that-does-not-exist"
        assert put(secret=None, users="ana, bob").status_code == 204 and config.OIDC_CLIENT_SECRET == "s"
        assert put(secret=None, issuer="http://127.0.0.2:1").status_code == 422  # a secret never follows another address
        shown = client.get("/api/settings").json()["access"]["accounts"]
        assert shown == {"issuer": issuer, "client": "tisserin", "users": "ana, bob", "hasSecret": True, "back": "https://tisserin.example/api/login/callback"}
        assert client.delete("/api/access/accounts").status_code == 204 and not config.OIDC_ISSUER
        assert client.put("/api/settings", json={"TISSERIN_OIDC_USERS": "*"}).status_code == 422
    finally:
        del client.headers["authorization"]


def test_a_secret_is_only_opened_by_the_workers(client):
    from tisserin import tools, vault
    path = "/api/access/secrets/mail-room"
    body = {"name": "Mail room", "url": "https://mail.example/v1", "header": "X-Key", "value": "s3cret-value", "new": True}
    assert client.put(path, json=body).status_code == 204 and client.put(path, json=body).status_code == 422  # taken
    everywhere = client.get("/api/settings").text + client.get("/api/changes").text + str(db.query("SELECT * FROM secrets")) + str(db.query("SELECT * FROM changes"))
    assert "s3cret-value" not in everywhere
    sent = tools.VAULT.headers
    assert sent("https://mail.example/v1/send?a=b") == sent("https://MAIL.example:443/v1") == {"X-Key": "s3cret-value"}
    for elsewhere in ("https://mail.example/v10", "https://mail.example/", "http://mail.example/v1", "https://mail.example.evil/v1", "https://mail.example/v1/../admin",
                      "https://mail.example/v1/%2e%2e/admin", "https://a@mail.example/v1", "https://mail.example:444/v1"):
        assert sent(elsewhere) == {}
    kept = {**body, "new": False, "value": None}
    assert client.put(path, json=kept | {"name": "Post"}).status_code == 204 and sent("https://mail.example/v1") == {"X-Key": "s3cret-value"}
    assert client.put(path, json=kept | {"url": "https://evil.example"}).status_code == 422 and client.put(path, json=kept | {"header": "X-Other"}).status_code == 422
    db.query("UPDATE secrets SET url = 'https://evil.example' WHERE slug = 'mail-room'")  # by hand, in the database
    assert sent("https://evil.example") == {}
    db.query("UPDATE secrets SET url = 'https://mail.example/v1' WHERE slug = 'mail-room'")
    with pytest.raises(ValueError, match="again"):  # other workers, with another key
        vault.Vault("another key").headers("https://mail.example/v1")
    assert client.delete(path).status_code == 204 and sent("https://mail.example/v1") == {} and client.delete(path).status_code == 404


def test_the_secrets_of_the_environment_are_taken_once(client):
    from tisserin import tools, vault
    assert tools.VAULT.headers("http://office.example/sessions") == {"Authorization": "Bearer from-the-environment"}
    try:
        assert client.delete("/api/access/secrets/office").status_code == 204
        tools.VAULT.begin()
        assert tools.VAULT.headers("http://office.example/sessions") == {}  # removed for good
        assert vault.Vault("").headers("http://office.example/sessions") == {"Authorization": "Bearer from-the-environment"}  # workers without a key
    finally:
        db.query("DELETE FROM secrets WHERE slug = 'office'")
        tools.VAULT.begin()


def test_the_keys_are_made_once(tmp_path, monkeypatch):
    from tisserin import keys
    monkeypatch.setenv("A_FOLDER", str(tmp_path))
    found = set()
    threads = [threading.Thread(target=lambda: found.add(keys.key("A_KEY", "A_FOLDER"))) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(found) == 1 and len(found.pop()) == 64 and [f.name for f in tmp_path.iterdir()] == ["key"]
    assert (tmp_path / "key").stat().st_mode & 0o077 == 0
    monkeypatch.setenv("A_KEY", "mine")
    assert keys.key("A_KEY", "A_FOLDER") == "mine" and keys.key("NO_KEY", "NO_FOLDER") == ""
    monkeypatch.setenv("A_FOLDER", str(tmp_path / "missing"))
    with pytest.raises(SystemExit, match="must exist"):
        keys.key("NO_KEY", "A_FOLDER")


def test_wrong_settings_are_refused_and_change_nothing(client, configured):
    zone = config.ZONE
    for wrong in ({"TISSERIN_TIMEZONE": "Mars/Base"}, {"TISSERIN_WORKERS": "many"}, {"TISSERIN_DATA_LANG": "xx"}, {"TISSERIN_TOKEN": "mine"}, {"DATABASE_URL": "x"}):
        assert client.put("/api/settings", json=wrong).status_code == 422
    assert config.ZONE is zone
    assert client.put("/api/settings", json={"TISSERIN_WORKERS": "7", "TISSERIN_TIMEZONE": "Asia/Tokyo"}).status_code == 204
    assert (config.WORKERS, config.ZONE.key) == (7, "Asia/Tokyo")


def test_a_secret_never_follows_another_address(client, configured):
    put = lambda values: client.put("/api/settings", json=values).status_code
    assert put({"LOKI_URL": "http://one:3100", "LOKI_TOKEN": "first"}) == 204
    assert put({"LOKI_URL": "http://two:3100"}) == 422 and put({"LOKI_URL": "http://two:3100", "LOKI_TOKEN": None}) == 422
    assert put({"LOKI_URL": "http://two:3100", "LOKI_TOKEN": "second"}) == 204
    changes = client.get("/api/changes").json()
    old = [c["id"] for c in changes if c["name"] in ("LOKI_URL", "LOKI_TOKEN") and not c["current"]][:2]
    for change in old:  # the address alone or the token alone: both come back
        put({"LOKI_URL": "http://two:3100", "LOKI_TOKEN": "second"})
        assert client.post(f"/api/changes/{change}/restore").status_code == 204
        assert (config.LOKI, config.LOKI_TOKEN) == ("http://one:3100", "first")


def test_without_a_key_the_settings_are_only_shown(client, monkeypatch):
    from tisserin import settings
    monkeypatch.setattr(settings, "CIPHER", None)
    assert client.get("/api/settings").json()["editable"] is False
    assert client.put("/api/settings", json={"TISSERIN_WORKERS": "9"}).status_code == 409


def test_a_connection_is_tried_before_it_is_saved(client, configured):
    assert client.post("/api/settings/services/kafka/test", json={}).status_code == 204
    before = config.LOKI
    assert client.post("/api/settings/services/loki/test", json={"LOKI_URL": "http://127.0.0.1:9"}).status_code == 502
    assert config.LOKI == before


def test_the_first_page(client, monkeypatch):
    db.query("UPDATE workflows SET enabled = false")  # those of the other tests could come first: only five are shown
    w = save(client, graph({"c": ("cron", "0 9 * * *"), "p": ("prompt", "Go"), "a": ("agent", "failing")}, "c>p", "p>a")).json()
    start(client, w, "c")
    mine = lambda key: [x for x in client.get("/api/home").json()[key] if x.get("workflow_id", x.get("id")) == w["id"]]  # noqa: E731
    until(lambda: mine("failed"))
    [failed], [shown] = mine("failed"), mine("workflows")
    assert "nope" in failed["error"] and failed["nodes"] == ["a"] and mine("last")[0]["status"] == "failed"
    assert shown["runs"] == ["failed"] and shown["starts"] == [{"type": "cron", "value": "0 9 * * *"}] and shown["next_at"] == min(c["next_at"] for c in mine("coming"))
    found = client.get("/api/home").json()
    order = [x["last_at"] for x in found["workflows"]]
    ran = [x for x in order if x]
    assert shown["last_at"] == mine("last")[0]["created_at"] and order == sorted(ran, reverse=True) + [None] * (len(order) - len(ran))
    health = found["health"]
    assert health["engines"] >= 1 and health["workers"] >= 1 and health["places"] == health["workers"] * config.WORKERS and health["database"] >= 1
    monkeypatch.setattr(db.pool, "connection", lambda **_: (_ for _ in ()).throw(psycopg.OperationalError("down")))
    assert client.get("/api/home").json()["health"]["database"] is None


def http_errors(value="POST", links=("c>h",), **params):
    g = graph({"c": ("cron", "0 9 * * *"), "p": ("json", "{}"), "h": ("http", value)}, *links)
    found = Graph.model_validate(with_params(g, "h", **params))
    return structure_errors(found) or [e["text"] for e in activation_errors(found) if e["node"] == "h"]


def test_http_node_checks():
    url = "https://api.example.com"
    assert not http_errors(url=url) and not http_errors("GET", ("c>h@url",))
    assert not http_errors(links=("c>h", "p>h@body"), url=url)
    assert http_errors() == ["Missing address."]
    assert http_errors(url="ftp://x") == ["The address starts with http:// or https://."]
    assert http_errors("TRACE", url=url) == ["Choose a method."]
    assert http_errors(url=url, links=("p>h@body",)) == ["Nothing starts it."]
    assert http_errors(url=url, links=()) == ["Input not connected."]
    assert http_errors(url=url, body='{"a": }') == ["Invalid JSON."] and not http_errors(url=url, body='{"a": "{{x=1}}", "b": {{y=2}}, "id": "{{id}}"}')
    assert http_errors(url=url, body="{{agent}} {{text}}", **{"name.agent": "dev"}) == ["Missing: text"]
    assert not http_errors(links=("c>h", "p>h@body"), url=url, body="{{agent}}")  # the cable takes its place
    assert http_errors(url=url, header1="a b") == ["Missing or wrong name of a header."] and http_errors(url=url, other="x") == ["Unknown setting: other"]
    assert "cable cannot go" in http_errors("GET", ("c>h@body",), url=url)[0]
    assert "cable cannot go" in http_errors(links=("c>h@name.x",), url=url)[0]


def web_server(answer=lambda h, b: (200, "{}")):
    seen = []

    def handle(handler, body):
        seen.append({"method": handler.command, "path": handler.path, "body": body.decode(), "headers": {k.lower(): v for k, v in handler.headers.items()}})
        return answer(handler, body)
    return (*serve(handle), seen)


def test_http_node_sends_what_cables_bring(client):
    _, url, seen = web_server(lambda *_: (200, '{"items": [{"id": 7}, {"id": "é"}]}'))
    fast, slow = agent(), agent()
    g = graph({"s": ("signal", "github.issue"), "a": ("agent", fast), "b": ("agent", slow), "h": ("http", "POST"), "v": ("preview", "")},
              "s>a", "s>b", "a>h@body", "b>h@value1", "h>v")
    w = save(client, with_params(g, "h", url=url + "/{{title}}?a=1", header1="X-Who", read="items.1.id")).json()
    assert w["enabled"]
    announce(client, "github.issue", {"issue": {"number": 7, "title": "a/b c", "body": "x"}})
    finish(client, id=received(fast)[0][1], result='{"a": "{{title}}", "id": "{{id}}"}')
    time.sleep(0.5)
    assert not seen  # it waits for every cable
    finish(client, id=received(slow)[0][1], result="ana")
    run = until(lambda: runs(client, w, status="done"))[0]
    [asked] = seen
    step = next(s for s in run["steps"] if s["node_id"] == "h")
    assert asked["method"] == "POST" and asked["path"] == "/a%2Fb%20c?a=1" and asked["headers"]["x-who"] == "ana" and asked["headers"]["content-type"] == "application/json"
    assert json.loads(asked["body"]) == {"a": "{{title}}", "id": f"{run['id']}:h"}
    held = client.get(f"/api/runs/{run['id']}/steps/{step['key']}").json()
    assert held["output"] == "é" and json.loads(held["input"])["method"] == "POST"


def test_http_node_writes_json_safely(client):
    _, url, seen = web_server()
    g = graph({"p": ("prompt", 'say "hi"\nand \\ go'), "j": ("json", '{"k": [1]}'), "l": ("agent", "echo"), "h": ("http", "POST")}, "p>l", "l>h@name.text", "j>h@name.more")
    w = save(client, with_params(g, "h", url=url, body='{"text": "{{text}}", "more": {{more}}, "level": "{{level=low}}"}'), False).json()
    start(client, w, "p")
    runs(client, w, status="done")
    assert json.loads(seen[0]["body"]) == {"text": 'say "hi"\nand \\ go', "more": {"k": [1]}, "level": "low"}


def test_http_node_answers_later(client):
    _, url, seen = web_server(lambda *_: (202, ""))
    g = graph({"p": ("prompt", "go"), "l": ("agent", "echo"), "h": ("http", "POST"), "v": ("preview", "")}, "p>l", "l>h@name.text", "h>v")
    w = save(client, with_params(g, "h", url=url, body='{"id": "{{id}}", "agent": "{{agent}}", "text": "{{text}}"}', wait="callback", read="result", **{"name.agent": "dev"}), False).json()
    start(client, w, "p")
    until(lambda: seen)
    asked = json.loads(seen[0]["body"])
    assert asked["agent"] == "dev" and asked["text"] == "go"
    settled()
    assert runs(client, w)[0]["status"] == "running"
    finish(client, id=asked["id"], status="done", result="all good", url="https://office/1", agent="dev")
    run = runs(client, w, status="done")[0]
    assert outputs(client, run)[-2:] == ["all good", "all good"] and next(s for s in run["steps"] if s["node_id"] == "h")["url"] == "https://office/1"


def test_http_node_failures(client):
    answers = iter([(200, '{"error": "unknown agent"}'), (404, "no such page"), (200, "plain"), (302, "")])
    _, url, _ = web_server(lambda *_: next(answers))

    def fails(method, **params):
        w = save(client, with_params(graph({"p": ("prompt", "x"), "l": ("agent", "echo"), "h": ("http", method)}, "p>l", "l>h"), "h", **params), False).json()
        start(client, w, "p")
        run = runs(client, w, status="failed")[0]
        return next(s["error"] for s in run["steps"] if s["node_id"] == "h")
    assert fails("POST", url=url, wait="callback") == "unknown agent"
    assert fails("GET", url=url) == "HTTP 404: no such page"
    assert fails("GET", url=url, read="a.b") == "The answer is not JSON."
    assert fails("POST", url=url) == "HTTP 302"
    assert "Missing: x" in fails("GET", url=url + "/{{x}}")


def test_http_node_is_not_sent_without_all_it_needs(client):
    _, url, seen = web_server()
    g = graph({"p": ("prompt", "x"), "l": ("agent", "echo"), "f": ("if", "is"), "h": ("http", "POST"), "z": ("preview", "")}, "p>l", "l>f", "f:true>h@body", "l>h", "h>z")
    w = save(client, with_params(with_params(g, "f", value="never"), "h", url=url), False).json()
    start(client, w, "p")
    runs(client, w, status="done")
    assert not seen


def test_a_token_stays_in_the_worker(client, monkeypatch):
    """It is added for its address only, and shows nowhere."""
    from tisserin.tools import VAULT
    _, url, seen = web_server()
    assert client.put("/api/access/secrets/sessions", json={"name": "Sessions", "url": url + "/sessions", "value": "Bearer s3cret", "new": True}).status_code == 204
    given = VAULT.headers
    port = urlsplit(url).port
    assert given(url + "/sessions") and given(url + "/sessions/1?x=1")
    for other in (url + "/sessionsX", url + "/other", url + "/sessions/../other", url + "/sessions/%2e%2e/other", f"http://127.0.0.1:{port + 1}/sessions",
                  f"https://127.0.0.1:{port}/sessions", f"http://127.0.0.1:{port}@evil.example/sessions", f"http://evil@127.0.0.1:{port}/sessions"):
        assert not given(other), other
    w = save(client, with_params(graph({"p": ("prompt", "x"), "l": ("agent", "echo"), "h": ("http", "POST")}, "p>l", "l>h@body"), "h", url=url + "/sessions", header1="authorization", value1="mine"), False).json()
    start(client, w, "p")
    run = runs(client, w, status="done")[0]
    assert seen[0]["headers"]["authorization"] == "Bearer s3cret"
    for page in (f"workflows/{w['id']}", f"workflows/{w['id']}/runs", "settings", "config", *(f"runs/{run['id']}/steps/{s['key']}" for s in run["steps"])):
        assert "s3cret" not in client.get(f"/api/{page}").text
