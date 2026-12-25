"""The locales/<lang>.json hold texts that exist, and what Tisserin writes in the data. The interface may stay in English: python scripts/check_locales.py"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
SAID = re.compile(r"""\bsaid\(\s*["'](.+?)["'][,)]""")
CALL = re.compile(r"""\b(?:t|said)\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")


def titles() -> set[str]:
    """The parts of a union, looked up by type of node."""
    found = re.search(r"^TITLES = \{(.*?)\}$", (ROOT / "tisserin/graph.py").read_text("utf-8"), re.M | re.S)[1]
    return set(re.findall(r': "([^"]+)"', found))


def used() -> set[str]:
    found = {"Error {status}."}
    for file in [*ROOT.glob("tisserin/*.py"), *(f for f in ROOT.glob("web/src/*.js*") if ".test." not in f.name)]:
        found |= {a or b for a, b in CALL.findall(file.read_text("utf-8"))}
    return found | titles()


def written() -> set[str]:
    return titles() | {text for file in ROOT.glob("tisserin/*.py") for text in SAID.findall(file.read_text("utf-8"))}


def main() -> int:
    texts, wrong = used(), 0
    for file in sorted(ROOT.glob("tisserin/locales/*.json")):
        messages = json.loads(file.read_text("utf-8"))
        for title, names in (("missing", written() - set(messages)), ("unused", set(messages) - texts)):
            for text in sorted(names):
                print(f"{file.name}: {title}: {text}")
                wrong += 1
        for text, translated in messages.items():
            if sorted(re.findall(r"\{\w+\}", text)) != sorted(re.findall(r"\{\w+\}", translated)):
                print(f"{file.name}: different {{names}}: {text}")
                wrong += 1
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
