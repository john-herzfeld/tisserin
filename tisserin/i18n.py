"""Interface language. English text is the key; locales/<lang>.json translates it. The editor gets the same file."""
import json
import os
from pathlib import Path

LANG = os.environ.get("TISSERIN_LANG", "en").strip().lower() or "en"
_file = Path(__file__).with_name("locales") / f"{LANG}.json"
if LANG != "en" and not (LANG.isalpha() and _file.is_file()):
    raise SystemExit(f"TISSERIN_LANG={LANG}: no such language in tisserin/locales")
MESSAGES: dict[str, str] = {} if LANG == "en" else json.loads(_file.read_text("utf-8"))


def t(text: str, **values: object) -> str:
    text = MESSAGES.get(text, text)
    return text.format(**values) if values else text
