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


def holes(text: str) -> dict[str, str | None]:
    """The {{names}} of a text, each once, with their default. The editor finds the same (graph.js)."""
    found: dict[str, str | None] = {}
    for match in VARIABLE.finditer(text):
        if found.get(match[1]) is None:
            found[match[1]] = match[2]
    return found


def is_json(text: str) -> bool:
    """Would it be JSON, once its {{names}} are replaced?"""
    try:
        json.loads(VARIABLE.sub("0", text))
    except ValueError:
        return False
    return True


def fill_json(text: str, known: dict[str, str]) -> str:
    """The same as fill, for a JSON: between quotes a value stays a text, whatever it holds; elsewhere it is put as it is."""
    parts, last, quotes = [], 0, 0
    for match in VARIABLE.finditer(text):
        before = text[last:match.start()]
        quotes += len(re.findall(r'(?<!\\)(?:\\\\)*"', before))
        parts += [before, fill(match[0], known, quoted=quotes % 2 == 1)]
        last = match.end()
    return "".join((*parts, text[last:]))


def pick(content: str, path: str) -> str:
    """A part of a JSON: "result", "choices.0.message.content". Everything without a path. ValueError when there is nothing there."""
    if not (path := path.strip()):
        return content.strip()
    try:
        found = json.loads(content)
    except ValueError:
        raise ValueError(t("The answer is not JSON.")) from None
    for part in path.split("."):
        if isinstance(found, dict) and part in found:
            found = found[part]
        elif isinstance(found, list) and part.isdecimal() and int(part) < len(found):
            found = found[int(part)]
        else:
            raise ValueError(t("Nothing at {path} in the answer.", path=path))
    return found if isinstance(found, str) else json.dumps(found, ensure_ascii=False)


def clean(body: object) -> object:
    """Without the characters Postgres refuses."""
    return json.loads(NUL.sub(r"\1", json.dumps(body, ensure_ascii=False)).encode("utf-8", "replace"))


def placeholders(sql: str) -> list[str]:
    """The :names of a query, each once. The editor finds the same (graph.js)."""
    return list(dict.fromkeys(m["name"] for m in SQL.finditer(sql) if m["name"]))
