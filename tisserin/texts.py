"""The texts that go from one part to another: their size, and the {{names}} in them."""
import json
import re

from .config import VARIABLE
from .i18n import t

MAX_BYTES = 900_000  # also what a Kafka message can hold
# What holds a ":" in a query: a string, a name between quotes, a comment, a cast, or a value to give, :name.
SQL = re.compile(r"""'[^']*'|"[^"]*"|`[^`]*`|--[^\n]*|/\*.*?\*/|::|(?<![A-Za-z0-9_:]):(?P<name>[A-Za-z_][A-Za-z0-9_]{0,39})|:""", re.S)
NUL = re.compile(r"(?<!\\)((?:\\\\)*)\\u0000")


def variables(signals: list[dict]) -> dict[str, str]:
    """What {{name}} is worth in a run: the fields of the signal, and the labels of an alert. For signals that leave together, different
    values are joined with "|", which reads as a choice after =~."""
    found: dict[str, dict[str, None]] = {}
    for signal in signals:
        if labels := signal.get("labels"):
            found.setdefault("labels", {})[", ".join(f"{k}={v}" for k, v in sorted(labels.items()))] = None
        for name, value in {**signal.get("labels", {}), **{k: v for k, v in signal.items() if k not in ("id", "text", "labels")}}.items():
            text = ", ".join(map(str, value)) if isinstance(value, list) else value if isinstance(value, str) else json.dumps(value)
            found.setdefault(name, {})[text] = None
    return {name: "|".join(texts) for name, texts in found.items()}


def fill(text: str, known: dict[str, str], quoted: bool = False) -> str:
    """Replaces the {{names}}. quoted: for a query, where the value is between quotes. ValueError when one is missing."""
    def value(match: re.Match) -> str:
        if match[1] not in known:
            if match[2] is not None:
                return match[2]
            raise ValueError(t("{name} is not in what started this workflow", name=match[0]))
        return json.dumps(known[match[1]], ensure_ascii=False)[1:-1] if quoted else known[match[1]]
    return VARIABLE.sub(value, text)


def clean(body: object) -> object:
    """Without the characters Postgres refuses."""
    return json.loads(NUL.sub(r"\1", json.dumps(body, ensure_ascii=False)).encode("utf-8", "replace"))


def placeholders(sql: str) -> list[str]:
    """The :names of a query, each once. The editor finds the same (graph.js)."""
    return list(dict.fromkeys(m["name"] for m in SQL.finditer(sql) if m["name"]))
