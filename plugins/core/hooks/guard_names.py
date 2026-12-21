"""The names the protected-file guards and their fail-closed fallbacks share: one list, two readers.

grants_guard.py reads these to decide a call; dispatch.py reads them to build the coarse text check that
stands in when grants_guard cannot load. Both import this one file, so a name added here protects in both
places and the two cannot drift. Plain data and no imports beyond `re`, so it loads whenever Python does.
"""
from __future__ import annotations

import re

SEP = r"[\\/]+"

# Files an agent must not read-modify or write, by file name wherever the file sits: (name, kind).
PROTECTED_NAMES = (("grants.toml", "grants"), (".claude.json", "trust"), ("usage-allocation.toml", "usage"),
                   ("usage-allocation.cache", "usage"), ("plan-meter.json", "usage"),
                   ("agent-jobs-cap.toml", "usage"), ("usage-orders.json", "usage"), ("week-picks.json", "picks"),
                   ("ci-runners.toml", "ci"), ("token-access.toml", "tokens"))

# Raw text naming a protected file in any spelling of its folder: (regex source, kind), matched case-insensitively.
# The board server's token file (interjector/board_token) is listed here: an agent neither reads nor writes it.
NAMED = (
    (r"grants\.toml", "grants"),
    (r"\.claude\.json", "trust"),
    (r"\.gnomonkit" + SEP + r"trust\b|\btrust" + SEP + r"state\.json", "trust-state"),
    (r"usage-allocation\.(?:toml|cache)|plan-meter\.json|agent-jobs-cap\.toml|usage-orders\.json", "usage"),
    (r"week-picks\.json", "picks"),
    (r"dispatch" + SEP + r"roles\.json", "roles"),
    (r"usage" + SEP + r"audit\.jsonl", "usage"),
    (r"interjector" + SEP + r"board_token", "boardtoken"),
    (r"dispatch" + SEP + r"answers\b", "answers"),
    (r"ci-runners\.toml", "ci"),
    (r"token-access\.toml", "tokens"),
    (r"switches" + SEP + r"audit\.jsonl", "switches"),
)

# `gnomonkit <area> <word>`: the areas whose subcommands change what a session may do.
GK_AREAS = ("grants", "trust", "setup", "usage", "ci", "tokens", "blocks", "switches")
GK_WORD = r"gnomonkit(?:\.py|\.cmd|\.exe|\.ps1)?[\"']?\s+[\"']?"
# `gnomonkit work week pick|unpick|clear`: the owner's picks for the week.
GK_WEEK = GK_WORD + r"work[\"']?\s+[\"']?week[\"']?\s+[\"']?(?:pick|unpick|clear)\b"
# Other text that reaches the limit route's inputs: the variable that marks a board call, the claude-command
# test override (the session list), and adopting a session (which writes a role).
EXTRA = (r"GNOMONKIT_BOARD_ACTION", r"GNOMONKIT_CLAUDE_CMD",
         r"session-dispatch" + SEP + r"dispatch\.py[\"']?\s+[\"']?adopt\b")

# The sync gate's folder.
SYNC = (r"\.gnomonkit" + SEP + r"sync\b", r"\bgnomonkit" + SEP + r"sync\b")


def grants_fallback() -> "re.Pattern":
    """One pattern for everything above: what the dispatcher checks while grants_guard cannot load."""
    parts = [re.escape(n) for n, _ in PROTECTED_NAMES] + [p for p, _ in NAMED] + list(EXTRA)
    parts.append(GK_WORD + r"(?:" + "|".join(GK_AREAS) + r")\b")
    parts.append(GK_WEEK)
    return re.compile("|".join(parts), re.I)


def sync_fallback() -> "re.Pattern":
    return re.compile("|".join(SYNC), re.I)
