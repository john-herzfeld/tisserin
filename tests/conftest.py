"""The environment is read once, at import: it is set here, before anything else."""
import os
import tempfile
from pathlib import Path

os.environ.update({
    "TISSERIN_KEY": "a key for the tests",
    "TISSERIN_WORKER_KEY": "a key for the workers of the tests",
    "TISSERIN_HTTP_OFFICE": "http://office.example/sessions | Authorization: Bearer from-the-environment",
    "TISSERIN_TIMEZONE": "Europe/Paris",
    "TISSERIN_WORKERS": "8",
    "TISSERIN_AGENT_ECHO": "cat",
    "TISSERIN_AGENT_FAILING": "sh -c 'echo nope >&2; exit 3'",
    "TISSERIN_AGENT_SLOW": "sh -c 'sleep 60; echo late'",
    "TISSERIN_ACTION_TICKETS_CREATE": "printf '%s/%s' {{project}} {{text}}",
    "TISSERIN_SIGNAL_GITHUB_ISSUE": "number=issue.number, title=issue.title, author=issue.user.login, labels_list=issue.labels.name, text=issue.body",
    "TISSERIN_SIGNAL_SHOP_ORDER": "",
    "TISSERIN_WEBHOOK_TOKEN": "hook",
    "TISSERIN_NAMES": "team=Our team",
    "GRAFANA_URL": "http://127.0.0.1:1/grafana",
    "LOKI_URL": "http://127.0.0.1:1",
    "PROMETHEUS_URL": "http://127.0.0.1:1",
})
PLUGINS = Path(tempfile.mkdtemp())
(PLUGINS / "tickets.yaml").write_text("""
name: New ticket
fields:
  team: {label: Team, type: checkboxes, choices: {ops: Operations, dev: Development}}
  level: {type: choice, choices: [low, high], default: low}
  title: {label: Title, empty: first line}
call:
  url: "http://127.0.0.1:1/{{level}}"
  headers: {Authorization: "Bearer ${TOKEN}"}
  json: {title: "{{title}}", to: "{{team}}", about: "{{team}}: {{text}}", fixed: [1, true]}
output: text
""")
(PLUGINS / "shout.yaml").write_text("""
name: Shout
fields: {word: }
call: {command: [sh, -c, 'printf "%s %s %s" "$1" "$KEY" "$TISSERIN_PLUGIN_SHOUT_KEY"', x, "{{word}}!"], env: {KEY: "${KEY}"}}
""")
(PLUGINS / "broken.yaml").write_text("name: Broken\ncall: {url: https://x.example, headers: {A: '${DATABASE_URL}'}}")
os.environ.update({"TISSERIN_PLUGINS": str(PLUGINS), "TISSERIN_PLUGIN_TICKETS_TOKEN": "t0k", "TISSERIN_PLUGIN_SHOUT_KEY": "k3y",
                   "SMTP_HOST": "127.0.0.1", "SMTP_PORT": "1", "SMTP_FROM": "Tisserin <tisserin@example.com>", "SMTP_ALLOWED": "@example.com"})
if os.environ.get("KAFKA_BOOTSTRAP"):
    os.environ.update({
        "TISSERIN_AGENT_QUEUE": "kafka:queue",
        "TISSERIN_AGENT_OFFICE": "kafka:office | agent={{agent}}, prompt={{text}}, origin={{id}}, level={{level=low}}",
        "TISSERIN_ANSWER_OFFICE": "kafka:office-finished | id={{origin}}, url=https://office/{{session}}",
        "TISSERIN_SIGNAL_GRAFANA_ALERT": "status, rule, title, folder=domain, severity, labels",
    })

    from confluent_kafka import Producer
    from confluent_kafka.admin import AdminClient, NewTopic
    # A topic that lived before Tisserin, and what it held.
    servers = {"bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"]}
    admin = AdminClient(servers)
    admin.create_topics([NewTopic("bank.events", num_partitions=2)])["bank.events"].result()
    admin.create_topics([NewTopic("bank.empty", num_partitions=1)])["bank.empty"].result()
    old = Producer(servers)
    for partition in range(2):
        old.produce("bank.events", b'{"payment": {"amount": 1, "label": "old"}}', partition=partition)
    old.flush(10)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tisserin.app import app  # noqa: E402

WORKER = {}
HOOK = {"authorization": "Bearer hook"}


@pytest.fixture(scope="session")
def client():
    """The three parts, in this process: tests can look inside. test_scale.py starts them as they really are."""
    from tisserin.engine import Engine
    from tisserin.worker import Worker
    with TestClient(app, base_url="http://localhost:7474") as c:
        parts = [Engine(), WORKER.setdefault("it", Worker())]
        for part in parts:
            part.start()
        yield c
        for part in parts:
            part.stop(2)
