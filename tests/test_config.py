"""What the environment may hold, and what it is refused for. Each case runs in a new process: the settings are read once."""
import json
import os
import re
import subprocess
import sys

import pytest

from tisserin.i18n import t
from tisserin.config import parse_plugin, parse_target


def load(expression: str, **env):
    return subprocess.run([sys.executable, "-c", f"import json; from tisserin import config; print(json.dumps({expression}))"],
                          env={"PATH": os.environ["PATH"], **env}, capture_output=True, text=True)


def test_names_and_targets():
    env = {"TISSERIN_AGENT_CODE_REVIEW": "claude -p --model {{model}}", "TISSERIN_AGENT_OFF": "",
           "TISSERIN_ACTION_SLACK_POST": "https://hooks.example/{{channel}} | Authorization: Bearer a:b"}
    found = load("[list(config.AGENTS), list(config.settings('slack.post')), config.ACTIONS['slack.post'].headers, list(config.AGENTS['code-review'].settings)]", **env)
    assert json.loads(found.stdout) == [["code-review"], ["channel"], {"Authorization": "Bearer a:b"}, ["model"]]


@pytest.mark.parametrize("name, value, said", [
    ("TISSERIN_AGENT_A", "kafka:topic", "KAFKA_BOOTSTRAP"), ("TISSERIN_ANSWER_A", "kafka:x", "KAFKA_BOOTSTRAP"), ("TISSERIN_SIGNAL_GRAFANA_ALERT", "status", "folder"), ("TISSERIN_AGENT_A", "cat 'x", "quotation"),
    ("TISSERIN_AGENT_A", "https://x | nope", "Header"), ("TISSERIN_ACTION_POST", "cat", "two parts"),
    ("TISSERIN_CALENDAR_A", "cat", "https"), ("TISSERIN_SIGNAL_A_B", "at=x", "'at'"), ("TISSERIN_WORKERS", "0", "whole number"), ("TISSERIN_TIMEZONE", "Mars/Base", "TISSERIN_TIMEZONE")])
def test_a_wrong_value_names_its_variable(name, value, said):
    refused = load("1", **{name: value})
    assert refused.returncode and name in refused.stderr and said in refused.stderr and "Traceback" not in refused.stderr


@pytest.mark.parametrize("text, said", [
    ("name: [", "expected"), ("name: A", "call"), ("{name: A, call: {url: https://x}, more: 1}", "unknown more"),
    ("{name: A, call: {url: 'https://x/{{who}}'}}", "who: not in fields"), ("{name: A, call: {url: 'https://{{who}}/'}, fields: {who: }}", "https"),
    ("{name: A, call: {url: https://x, command: cat}}", "or a command"), ("{name: A, call: {command: 'cat ${KEY}'}}", "env"),
    ("{name: A, call: {url: https://x}, fields: {text: }}", "text: cannot"), ("{name: A, call: {url: https://x}, fields: {a: {type: choice}}}", "choices"),
    ("{name: A, call: {url: https://x}, fields: {a: {type: choice, choices: [b], default: c}}}", "not one of"),
    ("{name: A, call: {url: https://x, headers: {A: '${TISSERIN_TOKEN}'}}}", "TISSERIN_PLUGIN_MY_APP_TISSERIN_TOKEN is not set")])
def test_a_wrong_plugin_says_why(text, said):
    with pytest.raises(ValueError, match=re.escape(said)):
        parse_plugin("my-app", text)


def test_languages():
    assert t("Over {count} steps.", count=3) == "Over 3 steps."
    code = "from tisserin import config; from tisserin.i18n import said, t; print(t('Alert'), said('Alert'), said('Unknown'))"
    found = subprocess.run([sys.executable, "-c", code], env={"PATH": os.environ["PATH"], "TISSERIN_DATA_LANG": "fr", "PYTHONIOENCODING": "utf-8"},
                           capture_output=True, text=True)
    assert found.stdout.split() == ["Alert", "Alerte", "Unknown"]


def test_a_command_is_not_a_shell():
    dated = parse_target("X", "book {{start:datetime}} {{end : datetime = }} {{who:text=me}}")
    assert dated.command == ("book", "{{start}}", "{{end=}}", "{{who=me}}") and dated.datetimes == ["start", "end"]
    with pytest.raises(SystemExit):
        parse_target("X", "book {{start:day}}")
    assert parse_target("X", "echo a | b").command == ("echo", "a", "|", "b")


def test_names_of_several_words_and_kafka_formats():
    env = {"KAFKA_BOOTSTRAP": "x", "TISSERIN_SIGNAL_ISSUE_BOARD__ISSUE_CHANGED": "", "TISSERIN_NAMES": "issue-board=GitHub, issue-board.issue-changed=Issue",
           "TISSERIN_ACTION_NEWS_ITEMS": "kafka:news | id={{id}}, text={{text}}, days={{ days = 7 }}, type={{type=}}"}
    found = load("[list(config.SIGNALS), config.title('issue-board'), config.title('issue-changed', 'issue-board.issue-changed'),"
                 "config.settings('news.items'), config.ACTIONS['news.items'].fields]", **env)
    assert json.loads(found.stdout) == [["issue-board.issue-changed"], "GitHub", "Issue", {"days": "7", "type": ""},
                                        {"id": "{{id}}", "text": "{{text}}", "days": "{{days=7}}", "type": "{{type=}}"}]
