"""Languages. English text is the key; locales/<lang>.json translates it, and what it does not hold stays in English.
t: the interface (the editor gets the same file). said: what Tisserin writes in the data, read by agents and actions."""
import json
import os
from pathlib import Path


def read(variable: str, lang: str) -> dict[str, str]:
    file = Path(__file__).with_name("locales") / f"{lang}.json"
    if lang != "en" and not (lang.isalpha() and file.is_file()):
        raise SystemExit(f"{variable}={lang}: no such language in tisserin/locales")
    return {} if lang == "en" else json.loads(file.read_text("utf-8"))


LANG = os.environ.get("TISSERIN_LANG", "").strip().lower() or "en"
MESSAGES, WRITTEN = read("TISSERIN_LANG", LANG), {}


def write(lang: str) -> None:
    global WRITTEN
    WRITTEN = read("TISSERIN_DATA_LANG", lang)


def t(text: str, **values: object) -> str:
    return filled(MESSAGES.get(text, text), values)


def said(text: str, **values: object) -> str:
    return filled(WRITTEN.get(text, text), values)


def filled(text: str, values: dict[str, object]) -> str:
    return text.format(**values) if values else text
