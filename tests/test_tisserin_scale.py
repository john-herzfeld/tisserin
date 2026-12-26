"""The parts as they really are: processes that only share a database. Some are killed while they work."""
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from collections import Counter

import httpx
import psycopg
import pytest

from .test_tisserin import graph, produce, serve, with_params

ROLES = {"web": 2, "engine": 2, "worker": 3}


@pytest.mark.parametrize("part, never", [
    ("app", "engine tools worker orders"), ("engine", "app tools worker kafka monitoring databases web listeners"), ("worker", "app engine graph orders triggers calendars listeners")])
def test_each_part_knows_only_its_work(part, never):
    code = f"import sys, tisserin.{part}; print([m for m in {never.split()!r} if 'tisserin.' + m in sys.modules] + ['httpx' for _ in 'x' if {part == 'engine'} and 'httpx' in sys.modules])"
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert found == "[]"


class Installation:
    def __init__(self, folder):
        self.folder, self.name = folder, f"scale_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {self.name}")
        self.address = os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/" + self.name
        self.asked: list[str] = []
        self.server, url = serve(self.tool)
        self.env = {**os.environ, "DATABASE_URL": self.address, "TISSERIN_WORKERS": "4", "PROMETHEUS_URL": url,
                    # Writes down each time it is run: never twice for the same step.
                    "TISSERIN_AGENT_CAREFUL": f"sh -c 'echo $TISSERIN_ID >> {folder}/done; sleep 0.3; cat'", "TISSERIN_AGENT_REMOTE": f"{url}/remote"}
        self.running, self.port = [], 7600
        for role, count in ROLES.items():
            for _ in range(count):
                self.start(role)
        self.webs = [until(lambda port=p: ready(port)) for p in (7600, 7601)]
        until(lambda: self.alive("engine") == 2 and self.alive("worker") == 3)

    def tool(self, handler, body):
        if handler.path.startswith("/api/v1/query"):
            time.sleep(0.2)
            return 200, json.dumps({"data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, "42"]}]}})
        self.asked.append(json.loads(body)["id"])
        self.path = handler.path
        return 200, json.dumps({"result": json.loads(body)["text"]})

    def start(self, role):
        env = {**self.env, "TISSERIN_PORT": str(self.port)}
        self.port += role == "web"
        process = subprocess.Popen([sys.executable, "-m", "tisserin", role], env=env, stderr=open(self.folder / f"{role}{len(self.running)}.log", "w"))
        self.running.append((role, process))
        return process

    def kill(self, role, how=signal.SIGKILL):
        found = next(p for r, p in self.running if r == role and p.poll() is None)
        found.send_signal(how)
        return found

    def query(self, sql, *params):
        with psycopg.connect(self.address, autocommit=True) as conn:
            return conn.execute(sql, params).fetchall()

    def alive(self, role):
        return self.query("SELECT count(*) FROM processes WHERE role = %s", role)[0][0]

    def logs(self):
        return "\n".join(f.read_text() for f in self.folder.glob("*.log"))

    def close(self):
        for _, process in self.running:
            process.kill()
            process.wait()
        self.server.shutdown()


def until(check, timeout=90):
    end = time.monotonic() + timeout
    while not (found := check()):
        assert time.monotonic() < end
        time.sleep(0.1)
    return found


def ready(port):
    try:
        return httpx.get(f"http://localhost:{port}/healthz").is_success and httpx.Client(base_url=f"http://localhost:{port}", timeout=30)
    except httpx.HTTPError:
        return None


@pytest.fixture
def tisserin(tmp_path):
    found = Installation(tmp_path)
    yield found
    found.close()


def make(web, g, enabled=False):
    w = web.post("/api/workflows", json={"name": "W"}).json()
    saved = web.put(f"/api/workflows/{w['id']}", json={"name": "W", "version": w["version"], "enabled": enabled, "graph": g})
    assert saved.status_code == 200, saved.text
    return w["id"]


def test_parts_can_die(tisserin):
    items = json.dumps([f"item {n}" for n in range(8)])
    g = graph({"p": ("prompt", items), "e": ("foreach", ""), "a": ("agent", "careful"), "b": ("agent", "remote"), "k": ("collect", "items"), "z": ("preview", ""),
               "m": ("metric", "up"), "y": ("preview", "")}, "p>e", "e>a", "a>b", "b>k", "k>z", "p>m", "m>y")
    one, two = tisserin.webs
    ids = [make(web, g) for web in (one, two)]
    for n in range(12):
        web = tisserin.webs[n % 2]
        assert web.post(f"/api/workflows/{ids[n % 2]}/runs", json={"node": "p"}).status_code == 201
    until(lambda: len(tisserin.asked) > 10)
    assert tisserin.query("SELECT count(*) FROM tasks WHERE worker IS NOT NULL")[0][0] > 4  # several are at work
    tisserin.kill("worker")
    tisserin.kill("engine")
    tisserin.kill("web")
    tisserin.start("worker")  # what an orchestrator does
    until(lambda: not tisserin.query("SELECT 1 FROM runs WHERE status = 'running'"), 150)

    assert not tisserin.query("SELECT 1 FROM inbox") and not tisserin.query("SELECT 1 FROM tasks") and not tisserin.query("SELECT 1 FROM tries")
    runs = tisserin.query("SELECT id::text, status FROM runs")
    lost = {f"{run}:{key}" for run, key in tisserin.query("SELECT run_id::text, key FROM steps WHERE status = 'failed' AND error = 'Interrupted by a restart.'")}
    assert len(runs) == 12 and not tisserin.query("SELECT 1 FROM steps WHERE status = 'failed' AND error <> 'Interrupted by a restart.'")
    assert 1 <= len(lost) <= 4  # only what the dead worker was doing
    assert {run for run, status in runs if status == "failed"} == {step.split(":")[0] for step in lost}
    # Nothing was done twice, and all the rest was done.
    commands, asked = Counter((tisserin.folder / "done").read_text().split()), Counter(tisserin.asked)
    assert set(commands.values()) == {1} and set(asked.values()) == {1} and len(commands) == 12 * 8
    assert len(asked) >= 12 * 8 - len(lost)
    # A reading can be done again: none failed.
    assert [r[0] for r in tisserin.query("SELECT DISTINCT output FROM steps WHERE node_id = 'y'")] == ["42"]
    assert tisserin.query("SELECT count(*) FROM steps WHERE node_id = 'z'")[0][0] == sum(status == "done" for _, status in runs)
    assert "Traceback" not in tisserin.logs()


def test_an_orderly_stop_loses_nothing(tisserin):
    """docker compose up, or a rolling update: a worker ends what it began."""
    items = json.dumps(list(range(30)))
    w = make(tisserin.webs[0], graph({"p": ("prompt", items), "e": ("foreach", ""), "a": ("agent", "careful"), "k": ("collect", "items"), "z": ("preview", "")}, "p>e", "e>a", "a>k", "k>z"))
    tisserin.webs[1].post(f"/api/workflows/{w}/runs", json={"node": "p"})
    until(lambda: tisserin.query("SELECT 1 FROM steps WHERE node_id = 'a' AND status = 'done'"))
    stopped = [tisserin.kill(role, signal.SIGTERM) for role in ("worker", "engine")]
    assert [p.wait(25) for p in stopped] == [0, 0] and (tisserin.alive("worker"), tisserin.alive("engine")) == (2, 1)
    until(lambda: tisserin.query("SELECT 1 FROM runs WHERE status = 'done'"))
    assert tisserin.query("SELECT output FROM steps WHERE node_id = 'z'") == [(items,)]


def test_a_long_loop_lets_the_others_through(tisserin):
    web, work = tisserin.webs[0], lambda n: graph({"p": ("prompt", json.dumps(list(range(n)))), "e": ("foreach", ""), "a": ("agent", "careful")}, "p>e", "e>a")
    long, short = make(web, work(200)), make(web, work(3))
    started = web.post(f"/api/workflows/{long}/runs", json={"node": "p"}).json()["id"]
    waiting = lambda: tisserin.query("SELECT count(*) FROM tasks WHERE run_id = %s AND worker IS NULL", started)[0][0]
    until(lambda: 0 < waiting() < 188)
    before, other = waiting(), web.post(f"/api/workflows/{short}/runs", json={"node": "p"}).json()["id"]
    until(lambda: tisserin.query("SELECT 1 FROM runs WHERE id = %s AND status = 'done'", other))
    assert before - waiting() < 60 and waiting() > 60  # it went ahead of those that were waiting
    until(lambda: tisserin.query("SELECT 1 FROM runs WHERE id = %s AND status = 'done'", started))


def test_what_brings_engines_down_is_given_up(tisserin):
    w = make(tisserin.webs[0], graph({"p": ("prompt", "x"), "z": ("preview", "")}, "p>z"))
    # As if three engines had died on it: the fourth does not try.
    first = tisserin.webs[0].post(f"/api/workflows/{w}/runs", json={"node": "p"}).json()["id"]
    until(lambda: tisserin.query("SELECT 1 FROM runs WHERE id = %s AND status = 'done'", first))
    [(place,)] = tisserin.query("SELECT last_value FROM inbox_id_seq")
    with psycopg.connect(tisserin.address, autocommit=True) as conn:
        conn.execute("INSERT INTO tries (id, n) VALUES (%s, 3)", (place + 1,))
    second = tisserin.webs[0].post(f"/api/workflows/{w}/runs", json={"node": "p"}).json()["id"]
    until(lambda: tisserin.query("SELECT 1 FROM runs WHERE id = %s AND status = 'failed'", second))
    third = tisserin.webs[0].post(f"/api/workflows/{w}/runs", json={"node": "p"}).json()["id"]
    until(lambda: tisserin.query("SELECT 1 FROM runs WHERE id = %s AND status = 'done'", third))


@pytest.mark.skipif(not os.environ.get("KAFKA_BOOTSTRAP"), reason="needs Kafka")
def test_two_webs_read_the_same_topic(tisserin):
    from tisserin import kafka
    kafka.create_topics(["bank.scale"])
    make(tisserin.webs[0], with_params(graph({"k": ("kafka", "bank.scale"), "z": ("preview", "")}, "k>z"), "k", text="n"), True)
    until(lambda: tisserin.query("SELECT 1 FROM places WHERE topic = 'bank.scale'"))
    time.sleep(3)
    for n in range(20):
        produce("bank.scale", {"n": str(n)})
        if n == 10:
            tisserin.kill("web")
    until(lambda: len(tisserin.query("SELECT 1 FROM runs WHERE status = 'done'")) >= 20)
    time.sleep(2)
    assert sorted(int(o) for o, in tisserin.query("SELECT output FROM steps WHERE node_id = 'z'")) == list(range(20))


def test_settings_reach_every_process(tisserin):
    """An agent added in the page of one web is used by engines and workers already started, then changes of address."""
    one, two = tisserin.webs
    address = tisserin.env["TISSERIN_AGENT_REMOTE"].removesuffix("/remote")
    for path in ("first", "second"):
        saved = one.put("/api/settings/agents/added", json={"url": f"{address}/{path}", "new": path == "first"})
        assert saved.status_code == 204, saved.text
        until(lambda: any(a["slug"] == "added" and a["url"].endswith(path) for a in two.get("/api/settings").json()["agents"]))
        until(lambda: any(a["slug"] == "added" for a in two.get("/api/config").json()["agents"]))
        time.sleep(1)
        before = len(tisserin.asked)
        w = make(two, graph({"a": ("button", ""), "p": ("prompt", "Go"), "b": ("agent", "added")}, "a>p", "p>b"))
        assert two.post(f"/api/workflows/{w}/runs", json={"node": "a", "output": ""}).status_code == 201
        until(lambda: len(tisserin.asked) > before)
        assert tisserin.path == f"/{path}"
        until(lambda: not tisserin.query("SELECT 1 FROM runs WHERE status = 'running'"))
        assert not tisserin.query("SELECT 1 FROM runs WHERE status <> 'done'"), tisserin.logs()
