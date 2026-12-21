"""gnomonkit audit-log: the recorded decisions, from every audit file, in one list.

    gnomonkit audit-log [--area A ...] [--kind K ...] [--since WHEN] [--limit N] [--json]

Gnomonkit logs decisions and changes as append-only JSON lines, one file per area under the Gnomonkit home:
`dispatch/audit.jsonl` (orchestration decisions, grant changes, stops, handoffs, board actions),
`trust/audit.jsonl` (folder trust) and `usage/audit.jsonl` (budget and shares). This reads them all, merges
them newest first and filters them:

- `--area` keeps one area (repeat for several): the folder name, such as dispatch, trust or usage;
- `--kind` keeps one kind of record (repeat for several): its `event` field, such as decision or handoff;
- `--since` keeps records from then on: a date (2026-01-31), a date and time, or an age such as 30m, 12h, 7d;
- `--limit` caps the list (default 50; 0 = all).

`--json` prints {"records": [...]}, each record as written plus `area`. Read-only; a line that is not JSON is
skipped and counted.
"""
from __future__ import annotations

import datetime
import glob
import json
import os
import re

from . import _common as C

DEFAULT_LIMIT = 50
_AGE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([mhdw])\s*$", re.I)
_UNIT_S = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
# Fields every record has, or that say nothing on one line; the rest are shown as key=value.
_QUIET = ("time", "event", "area")


def parse_since(text: str | None, now: datetime.datetime | None = None) -> datetime.datetime | None:
    """A UTC datetime from a date, a date and time, or an age (30m, 12h, 7d, 2w); None for no filter."""
    if not text:
        return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    m = _AGE.match(text)
    if m:
        return now - datetime.timedelta(seconds=float(m.group(1)) * _UNIT_S[m.group(2).lower()])
    try:
        t = datetime.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        raise C.CommandError("--since: a date (2026-01-31), a date and time, or an age such as 12h or 7d: %r"
                             % text, 2) from None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def record_time(rec: dict) -> datetime.datetime | None:
    try:
        t = datetime.datetime.fromisoformat(str(rec.get("time") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def audit_files(home: str | None = None) -> dict:
    """{area: path} for every <home>/<area>/audit.jsonl."""
    home = home or C.gnomonkit_home()
    out = {}
    for path in sorted(glob.glob(os.path.join(glob.escape(home), "*", "audit.jsonl"))):
        if os.path.isfile(path) and not os.path.islink(path):
            out[os.path.basename(os.path.dirname(path))] = path
    return out


def read_records(files: dict) -> tuple[list, int]:
    """([record + area], lines skipped) from `files` ({area: path})."""
    recs, bad = [], 0
    for area, path in files.items():
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    if not ln.strip():
                        continue
                    try:
                        d = json.loads(ln)
                    except ValueError:
                        bad += 1
                        continue
                    if isinstance(d, dict):
                        recs.append(dict(d, area=area))
                    else:
                        bad += 1
        except OSError:
            continue
    return recs, bad


def select(recs: list, areas=(), kinds=(), since: datetime.datetime | None = None, limit: int = DEFAULT_LIMIT) -> list:
    """The records that pass the filters, newest first; a record with no readable time sorts last and is dropped
    by --since."""
    areas = {a.lower() for a in areas or ()}
    kinds = {k.lower() for k in kinds or ()}
    out = []
    for r in recs:
        if areas and str(r.get("area") or "").lower() not in areas:
            continue
        if kinds and str(r.get("event") or "").lower() not in kinds:
            continue
        t = record_time(r)
        if since is not None and (t is None or t < since):
            continue
        out.append((t, r))
    floor = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    out.sort(key=lambda x: x[0] or floor, reverse=True)
    rows = [r for _, r in out]
    return rows[:limit] if limit else rows


def line(rec: dict) -> str:
    rest = " ".join("%s=%s" % (k, json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v)
                    for k, v in rec.items() if k not in _QUIET and v not in (None, "", [], {}))
    return "%s  %-8s %-14s %s" % (rec.get("time") or "?", rec.get("area") or "?", rec.get("event") or "-", rest)


def cmd_audit_log(args) -> int:
    since = parse_since(args.since)
    files = audit_files()
    recs, bad = read_records(files)
    rows = select(recs, args.area, args.kind, since, args.limit)
    if args.json:
        print(json.dumps({"records": rows, "skipped_lines": bad, "files": sorted(files)}, indent=2,
                         ensure_ascii=False))
        return 0
    if not files:
        print("no audit files under %s yet" % C.gnomonkit_home())
        return 0
    for r in rows:
        print(line(r))
    if not rows:
        print("no records match")
    if bad:
        print("(%d line%s not readable as JSON, skipped)" % (bad, "s" if bad != 1 else ""))
    return 0


def register(sub) -> None:
    p = sub.add_parser("audit-log", help="the recorded decisions (dispatch, grants, folder trust, usage), newest "
                                         "first; read-only", description=__doc__.split("\n\n")[0])
    p.add_argument("--area", action="append", default=[], metavar="A",
                   help="keep one area, such as dispatch, trust or usage (repeat for several)")
    p.add_argument("--kind", action="append", default=[], metavar="K",
                   help="keep one kind of record, its event, such as decision or handoff (repeat for several)")
    p.add_argument("--since", metavar="WHEN", help="a date, a date and time, or an age such as 12h or 7d")
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="at most this many (default %d; 0 = all)"
                   % DEFAULT_LIMIT)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_audit_log)
