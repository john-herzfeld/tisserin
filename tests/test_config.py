"""What the environment may hold, and what it is refused for. Each case runs in a new process: the settings are read once."""
import json
import os
import subprocess
import sys

import pytest

from tisserin.i18n import t
from tisserin.config import parse_target


def load(expression: str, **env):
    return subprocess.run([sys.executable, "-c", f"import json; from tisserin import config; print(json.dumps({expression}))"],
                          env={"PATH": os.environ["PATH"], **env}, capture_output=True, text=True)


def test_names_and_targets():
    env = {"TISSERIN_AGENT_CODE_REVIEW": "claude -p --model {{model}}", "TISSERIN_AGENT_OFF": "",
           "TISSERIN_ACTION_SLACK_POST": "https://hooks.example/{{channel}} | Authorization: Bearer a:b"}
    found = load("[list(config.AGENTS), list(config.settings('slack.post')), config.ACTIONS['slack.post'].headers, list(config.AGENTS['code-review'].settings)]", **env)
    assert json.loads(found.stdout) == [["code-review"], ["channel"], {"Authorization": "Bearer a:b"}, ["model"]]


@pytest.mark.parametrize("name, value, said", [
    ("TISSERIN_AGENT_A", "kafka:topic", "KAFKA_BOOTSTRAP"), ("TISSERIN_ANSWER_A", "kafka:x", "KAFKA_BOOTSTRAP"), ("TISSERIN_SIGNAL_A_B", "kafka:x | a", "KAFKA_BOOTSTRAP"), ("TISSERIN_SIGNAL_GRAFANA_ALERT", "status", "folder"), ("TISSERIN_AGENT_A", "cat 'x", "quotation"),
    ("TISSERIN_AGENT_A", "https://x | nope", "Header"), ("TISSERIN_ACTION_POST", "cat", "two parts"),
    ("TISSERIN_CALENDAR_A", "cat", "https"), ("TISSERIN_SIGNAL_A_B", "at=x", "'at'"), ("TISSERIN_WORKERS", "0", "whole number"), ("TISSERIN_TIMEZONE", "Mars/Base", "TISSERIN_TIMEZONE")])
def test_a_wrong_value_names_its_variable(name, value, said):
    refused = load("1", **{name: value})
    assert refused.returncode and name in refused.stderr and said in refused.stderr and "Traceback" not in refused.stderr


def test_languages():
    assert t("Over {count} steps.", count=3) == "Over 3 steps."
    said = subprocess.run([sys.executable, "-c", "from tisserin.i18n import t; print(t('Empty prompt.'))"],
                          env={"PATH": os.environ["PATH"], "TISSERIN_LANG": "fr", "PYTHONIOENCODING": "utf-8"}, capture_output=True, text=True)
    assert said.stdout.strip() == "Prompt vide."


def test_a_command_is_not_a_shell():
    assert parse_target("X", "echo a | b").command == ("echo", "a", "|", "b")


def test_names_of_several_words_and_kafka_formats():
    env = {"KAFKA_BOOTSTRAP": "x", "TISSERIN_SIGNAL_ISSUE_BOARD__ISSUE_CHANGED": "", "TISSERIN_NAMES": "issue-board=GitHub, issue-board.issue-changed=Issue",
           "TISSERIN_ACTION_NEWS_ITEMS": "kafka:news | id={{id}}, text={{text}}, days={{ days = 7 }}, type={{type=}}"}
    found = load("[list(config.SIGNALS), config.title('issue-board'), config.title('issue-changed', 'issue-board.issue-changed'),"
                 "config.settings('news.items'), config.ACTIONS['news.items'].fields]", **env)
    assert json.loads(found.stdout) == [["issue-board.issue-changed"], "GitHub", "Issue", {"days": "7", "type": ""},
                                        {"id": "{{id}}", "text": "{{text}}", "days": "{{days=7}}", "type": "{{type=}}"}]


def test_a_signal_from_a_topic():
    env = {"KAFKA_BOOTSTRAP": "x", "TISSERIN_SIGNAL_SHOP_ORDER": "kafka:orders.events | number=order.id, title", "TISSERIN_SIGNAL_SHOP_ALL": "kafka:orders.events"}
    found = load("[[s.topic, s.fields] for s in config.SIGNALS.values()]", **env)
    assert json.loads(found.stdout) == [["orders.events", {}], ["orders.events", {"number": "order.id", "title": "title"}]]
    refused = load("1", KAFKA_BOOTSTRAP="x", TISSERIN_SIGNAL_SHOP_ORDER="kafka: | number")
    assert refused.returncode and "kafka:topic" in refused.stderr
