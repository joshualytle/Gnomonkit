#!/usr/bin/env python3
"""Write the onboarding coverage table into docs/PREFERENCES.md, between its two markers.

    python scripts/onboarding_coverage.py           rewrite the table
    python scripts/onboarding_coverage.py --check   exit 1 when the table in the doc is out of date

The table comes from `gnomonkit setup coverage` (plugins/core/gnomonkit_cmds/_onboarding_coverage.py);
tests/test_onboarding.py runs the check.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC = os.path.join(ROOT, "docs", "PREFERENCES.md")
START, END = "<!-- onboarding-coverage:start -->", "<!-- onboarding-coverage:end -->"
sys.path.insert(0, os.path.join(ROOT, "plugins", "core"))

from gnomonkit_cmds import _onboarding_coverage as OC  # noqa: E402


def block() -> str:
    return "%s\n%s.\n\n%s\n%s" % (START, OC.summary()[:1].upper() + OC.summary()[1:], OC.markdown(), END)


def current() -> str:
    with open(DOC, encoding="utf-8") as fh:
        return fh.read()


def main(argv) -> int:
    text = current()
    if START not in text or END not in text:
        print("docs/PREFERENCES.md has no coverage markers", file=sys.stderr)
        return 1
    new = text[:text.index(START)] + block() + text[text.index(END) + len(END):]
    if "--check" in argv:
        if new != text:
            print("the onboarding coverage table in docs/PREFERENCES.md is out of date: run "
                  "`python scripts/onboarding_coverage.py`", file=sys.stderr)
            return 1
        return 0
    with open(DOC, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(new)
    print("docs/PREFERENCES.md: %s" % OC.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
