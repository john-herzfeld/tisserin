"""Every text shown must be in every locales/<lang>.json, and nothing else: python scripts/check_locales.py"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
CALL = re.compile(r"""\bt\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")


def used() -> set[str]:
    found = {"Error {status}."}
    for file in [*ROOT.glob("tisserin/*.py"), *(f for f in ROOT.glob("web/src/*.js*") if ".test." not in f.name)]:
        found |= {a or b for a, b in CALL.findall(file.read_text("utf-8"))}
    # Titles of the parts of a union, looked up by type of node.
    titles = re.search(r"^TITLES = \{(.*?)\}$", (ROOT / "tisserin/graph.py").read_text("utf-8"), re.M | re.S)[1]
    return found | set(re.findall(r': "([^"]+)"', titles))


def main() -> int:
    texts, wrong = used(), 0
    for file in sorted(ROOT.glob("tisserin/locales/*.json")):
        messages = json.loads(file.read_text("utf-8"))
        for title, names in (("missing", texts - set(messages)), ("unused", set(messages) - texts)):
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
