"""The environment is read once, at import: it is set here, before anything else."""
import os

os.environ.update({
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
if os.environ.get("KAFKA_BOOTSTRAP"):
    os.environ.update({
        "TISSERIN_AGENT_QUEUE": "kafka:queue",
        "TISSERIN_AGENT_OFFICE": "kafka:office | agent={{agent}}, prompt={{text}}, origin={{id}}, level={{level=low}}",
        "TISSERIN_ANSWER_OFFICE": "kafka:office-finished | id={{origin}}, url=https://office/{{session}}",
        "TISSERIN_SIGNAL_BANK_PAID": "kafka:bank.events | amount=payment.amount, text=payment.label",
        "TISSERIN_SIGNAL_BANK_AUDIT": "kafka:bank.events",
        "TISSERIN_SIGNAL_GRAFANA_ALERT": "status, rule, title, folder=domain, severity, labels",
    })

    from confluent_kafka import Producer
    from confluent_kafka.admin import AdminClient, NewTopic
    # A topic that lived before Tisserin, and what it held.
    servers = {"bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"]}
    admin = AdminClient(servers)
    admin.create_topics([NewTopic("bank.events", num_partitions=2)])["bank.events"].result()
    old = Producer(servers)
    for partition in range(2):
        old.produce("bank.events", b'{"payment": {"amount": 1, "label": "old"}}', partition=partition)
    old.flush(10)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tisserin.app import app  # noqa: E402

HOOK = {"authorization": "Bearer hook"}


@pytest.fixture(scope="session")
def client():
    with TestClient(app, base_url="http://localhost:7474") as c:
        yield c
