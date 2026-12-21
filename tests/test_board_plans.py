"""The board's roadmap and week: `board --json` keys, the page sections, Pick/Unpick and the plans cache.

Synthetic data only. The server runs on a free loopback port with a fake runner and a temporary
GNOMONKIT_HOME; the one end-to-end check runs core's `work week pick --from-board` in a temporary home.
"""
import json
import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_board_server import BOARD, H, TOKEN, call, srv  # noqa: E402,F401

REPO = "acme/tools"


def est(median, p25=None, p75=None, pct=True, **kw):
    e = {"state": "measured", "usd": {"p25": 1.0, "median": 2.0, "p75": 3.0}, "rate_source": "measured", "n": 9,
         "reference_class": "same size"}
    if pct:
        e["pct"] = {"p25": p25 if p25 is not None else median / 2, "median": median,
                    "p75": p75 if p75 is not None else median * 1.5}
    else:
        e["pct"], e["rate_source"] = None, "none"
    e.update(kw)
    return e


def item(n, state="open", **kw):
    i = {"ref": "%s#%d" % (REPO, n), "number": n, "title": "Item <%d>" % n, "state": state, "holder": None,
         "blockers": [], "size": "M", "milestone": "v1: First", "estimate": est(1.5)}
    i.update(kw)
    return i


ROADMAP = {"v": 1, "generated_at": "2026-01-05T00:00:00Z",
           "week": {"id": "2026-W02", "start": "2026-01-05T00:00:00Z", "end": "2026-01-12T00:00:00Z",
                    "source": "ISO week", "used_pct": None},
           "rate": {"usd_per_pct": 2.0, "source": "measured"}, "calibration": {}, "error_text": "measured error: 1.5x",
           "products": [{
               "repo": REPO, "folders": [], "sources": ["work.repo"], "weekly_pct": 20.0, "basis": "even split",
               "basis_text": "even split",
               "milestones": [
                   {"number": 1, "title": "v1: First", "plan": "v1", "due": "2026-01-20", "state": "open",
                    "open": 2, "closed": 3, "estimate": est(4.0),
                    "items": [item(5, holder="sub:a/b", state="active"), item(6, blockers=[5])],
                    "timeline": {"due": "2026-01-20", "projected_week": "2026-01-05", "projected": True,
                                 "late": False, "why": None}},
                   {"number": 2, "title": "v2: Later", "plan": "v2", "due": "2026-01-06", "state": "open",
                    "open": 1, "closed": 0, "estimate": {"state": "too few", "text": "too few finished items"},
                    "items": [item(7, size=None, estimate={"state": "too few", "text": "too few"})],
                    "timeline": {"due": "2026-01-06", "projected_week": "2026-01-12", "projected": True,
                                 "late": True, "why": None}}],
               "unplanned": {"items": [item(9, milestone=None, estimate=est(1.0, pct=False, no_size=True))],
                             "estimate": est(1.0, pct=False)},
               "history": [{"week": "2025-12-29", "closed": 2, "usd": 5.5, "measured": 2}],
               "open_items": 4, "read_at": "2026-01-05T00:00:00Z", "stale": False, "error": None, "limited": False}],
           "unreadable": [{"repo": "acme/gone", "error": "HTTP 404"}], "skipped": []}

WEEK = {"v": 1, "generated_at": "2026-01-05T00:00:00Z", "week": ROADMAP["week"],
        "picks": [dict(item(5, state="active"), picked_at="2026-01-05T01:00:00Z", cost_so_far=1.25),
                  {"ref": "acme/tools#99", "missing": True, "picked_at": "2026-01-05T01:00:00Z"}],
        "products": [{"repo": REPO, "picks": 1, "estimate": est(1.5), "cost_so_far": 1.25}],
        "total": est(30.0, 20.0, 40.0),
        "plan": {"used_pct": 50.0, "left_pct": 50.0, "ceiling_all": 90.0, "left_to_ceiling_pct": 40.0,
                 "source": "plan window"},
        "verdict": "tight", "verdict_text": "tight: the median fits the 40.0% left, the p75 does not",
        "rate": ROADMAP["rate"], "calibration": {}, "error_text": "measured error: 1.5x", "cost_so_far": 1.25,
        "note": "A pick is the owner's priority for the week, not an order to start anything."}


def board_with(**kw):
    b = dict(BOARD)
    b.update(kw)
    return b


# ---- the page --------------------------------------------------------------------------------------------
def test_static_page_shows_week_and_roadmap_without_buttons():
    from interjector import board
    page = board.render(board_with(roadmap=ROADMAP, week=WEEK))
    assert "<script" not in page and "<button" not in page
    for want in ("This week (ISO week, to 2026-01-12): 2 picks", 'class="chip tight"', 'class="bar"',
                 "40.0% to your ceiling", "1 pick, 1.5% of the week", "Roadmap", "v1: First",
                 "projected week of 2026-01-05", 'class="chip late"', "held by sub:a/b", "blocked by #5",
                 "In no milestone", "no plan rate yet", "no size", "too few finished items to estimate",
                 "Recent weeks: 2025-12-29: 2 closed ($5.50)", "acme/tools#99: not found",
                 "acme/gone could not be read: HTTP 404", "not an order to start anything",
                 "gnomonkit work week pick REF", "<details>"):
        assert want in page, want
    assert "Item &lt;5&gt;" in page and "Item <5>" not in page        # titles are escaped


def test_live_page_has_pick_and_unpick_buttons():
    from interjector import board
    page = board.render(board_with(roadmap=ROADMAP, week=WEEK), live=TOKEN)
    assert 'data-act="unpick" data-ref="acme/tools#5"' in page        # picked: Unpick, in both sections
    assert 'data-act="pick" data-ref="acme/tools#6"' in page
    assert 'data-act="pick" data-ref="acme/tools#9"' in page
    assert 'a === "pick" || a === "unpick"' in page


def test_page_without_plans_is_unchanged():
    from interjector import board
    page = board.render(board_with(roadmap=None, week=None))
    assert "This week" not in page and "Roadmap" not in page


def test_an_empty_week_and_over_verdict():
    from interjector import board
    over = dict(WEEK, verdict="over", verdict_text="over: more than is left")
    page = board.render(board_with(week=over))
    assert 'class="bar over"' in page and 'class="chip over"' in page
    assert board.week_line(dict(WEEK, picks=[])) == "Week: nothing picked (gnomonkit work week suggest)"
    assert board.week_line(WEEK) == "Week: 2 picks, about 30.0%; tight: the median fits the 40.0% left, the p75 does not"
    assert board.week_line(None) == ""
    usd_only = dict(WEEK, total=est(1.0, pct=False))
    assert "about $2.00" in board.week_line(usd_only)


# ---- the server ------------------------------------------------------------------------------------------
def test_pick_and_unpick_become_core_commands(srv):
    b = srv["base"] + "/api/"
    assert call(b + "pick", "POST", {"ref": "acme/tools#5"}, H)[0] == 200
    assert call(b + "unpick", "POST", {"ref": "acme/tools#5"}, H)[0] == 200
    assert srv["calls"] == [("core", ["work", "week", "pick", "acme/tools#5", "--from-board"]),
                            ("core", ["work", "week", "unpick", "acme/tools#5", "--from-board"])]


def test_pick_refuses_bad_refs_before_anything_runs(srv):
    b = srv["base"] + "/api/"
    for body in ({}, {"ref": "--from-board"}, {"ref": "-x#1"}, {"ref": "5"}, {"ref": "a b#1"}, {"ref": 7}):
        assert call(b + "pick", "POST", body, H)[0] == 400, body
    assert call(b + "pick", "POST", {"ref": "acme/tools#5"})[0] == 401          # no token
    assert srv["calls"] == []


def test_pick_is_audited_without_the_token(srv):
    import gk_grants as GR
    call(srv["base"] + "/api/pick", "POST", {"ref": "acme/tools#5"}, H)
    text = Path(GR.audit_path()).read_text(encoding="utf-8")
    acts = [r for r in map(json.loads, text.splitlines()) if r.get("event") == "board-action"]
    assert acts[-1]["action"] == "pick" and acts[-1]["kind"] == "core" and TOKEN not in text


def test_board_json_carries_roadmap_and_week(srv):
    srv["s"].collect = lambda: board_with(roadmap=ROADMAP, week=WEEK)
    code, body = call(srv["base"] + "/board.json", headers=H)
    data = json.loads(body)
    assert code == 200 and data["roadmap"]["v"] == 1 and data["week"]["verdict"] == "tight"


def test_a_core_action_invalidates_the_plans_cache(srv):
    seen = []

    class Plans:
        def invalidate(self):
            seen.append(1)

    srv["s"].plans_cache = Plans()
    call(srv["base"] + "/api/stop", "POST", {"id": "bg01"}, H)
    assert seen == []
    call(srv["base"] + "/api/pick", "POST", {"ref": "acme/tools#5"}, H)
    assert seen == [1]


# ---- reading core's JSON ---------------------------------------------------------------------------------
def test_fetch_plans_reads_both_and_fails_soft(monkeypatch):
    from interjector import ownerq as Q
    monkeypatch.delenv("GNOMONKIT_OWNER_QUEUE", raising=False)
    calls = []

    def runner(cwd, *argv):
        calls.append(argv)
        if argv[0] == "roadmap":
            return 0, json.dumps(ROADMAP), ""
        return 2, "", "no such command"            # an older core without `work week`

    got = Q.fetch_plans(runner=runner)
    assert got["roadmap"]["v"] == 1 and got["week"] is None
    assert sorted(calls) == [("roadmap", "--all", "--json"), ("week", "--json")]
    assert Q.fetch_plans(("week",), runner=runner) == {"roadmap": None, "week": None}
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "off")
    calls.clear()
    assert Q.fetch_plans(runner=runner) == {"roadmap": None, "week": None} and calls == []


def test_plans_cache_serves_the_copy_and_refreshes_after_invalidate(monkeypatch):
    from interjector import ownerq as Q
    monkeypatch.delenv("GNOMONKIT_OWNER_QUEUE", raising=False)
    state = {"n": 0, "t": 0.0, "week": True}

    def fetcher():
        state["n"] += 1
        return {"roadmap": dict(ROADMAP, n=state["n"]), "week": dict(WEEK, n=state["n"]) if state["week"] else None}

    c = Q.CachedPlans(ttl=60.0, fetcher=fetcher, clock=lambda: state["t"])
    first = c.get()
    assert first["loading"] and first["roadmap"] is None
    c.wait()
    got = c.get()
    assert got["roadmap"]["n"] == 1 and not got["loading"] and state["n"] == 1   # fresh: no refresh
    state["week"] = False
    c.invalidate()
    c.get()
    c.wait()
    got = c.get()
    assert got["roadmap"]["n"] == 2 and got["week"]["n"] == 1 and got["error"] == "not all read"  # week kept


def test_collect_adds_roadmap_and_week(monkeypatch):
    from interjector import board
    from interjector import ownerq as Q
    monkeypatch.setattr(board, "fetch_all", lambda: ([], None))
    monkeypatch.setattr(board, "agent_jobs", lambda: None)
    monkeypatch.setattr(Q, "fetch", lambda folders, with_work=False, repo_of=None: {"owner": [], "work": []})
    monkeypatch.setattr(Q, "fetch_plans", lambda kinds=("roadmap", "week"), runner=None, cwd=None:
                        {"roadmap": ROADMAP, "week": WEEK})
    b = board.collect(hosts=False)
    assert b["roadmap"] is ROADMAP and b["week"] is WEEK
    b = board.collect(hosts=False, queue=False)
    assert b["roadmap"] is None and b["week"] is None


# ---- end to end: the board's runner and core's owner-only check ----------------------------------------
def _dispatch(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"))
    before = sys.modules.pop("dispatch", None)
    import dispatch
    sys.modules.pop("dispatch", None)
    if before is not None:
        sys.modules["dispatch"] = before
    return dispatch


def test_board_runner_picks_through_core_with_the_token(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "no-profile.toml"))
    (home / "interjector").mkdir(parents=True)
    (home / "interjector" / "board_token").write_text("board-token-" + "x" * 16, encoding="utf-8")
    monkeypatch.delenv("GNOMONKIT_BOARD_ACTION", raising=False)
    dispatch = _dispatch(monkeypatch)
    rc, out = dispatch.board_runner("core", ["work", "week", "pick", REPO + "#5", "--from-board"])
    assert rc == 0, out
    picks = json.loads((home / "work" / "week-picks.json").read_text(encoding="utf-8"))
    assert [p["ref"] for w in picks["weeks"].values() for p in w["picks"]] == [REPO + "#5"]
    audit = [json.loads(x) for x in (home / "work" / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    assert audit[-1]["event"] == "week-pick" and audit[-1]["via"] == "board"
    assert "board-token" not in (home / "work" / "audit.jsonl").read_text(encoding="utf-8")
    # The token is the proof: the same command without it is refused and changes nothing.
    import subprocess
    from interjector import ownerq as Q
    env = dict(os.environ, GNOMONKIT_BOARD_ACTION="wrong")
    r = subprocess.run([sys.executable, str(Q.core_script()), "work", "week", "unpick", REPO + "#5", "--from-board"],
                       env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "board server's token" in (r.stderr + r.stdout)
    picks = json.loads((home / "work" / "week-picks.json").read_text(encoding="utf-8"))
    assert [p["ref"] for w in picks["weeks"].values() for p in w["picks"]] == [REPO + "#5"]


def test_plain_text_board_prints_the_week_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    dispatch = _dispatch(monkeypatch)
    monkeypatch.setattr(dispatch.B, "fetch_agents", lambda: ([], None))
    monkeypatch.setattr(dispatch.OQ, "fetch", lambda folders, with_work=False, repo_of=None, max_age=0.0:
                        {"owner": [], "work": []})
    monkeypatch.setattr(dispatch.OQ, "fetch_plans", lambda kinds=("roadmap", "week"), runner=None, cwd=None:
                        {"roadmap": None, "week": WEEK})
    monkeypatch.setattr(dispatch.UW, "board_line", lambda now=None: None)
    assert dispatch.main(["board", "--no-plans"]) == 0
    assert "Week: 2 picks, about 30.0%; tight" in capsys.readouterr().out


def test_board_ceiling_action_builds_a_core_command_with_a_number_only():
    from interjector import boardserver as BS
    assert BS.build("ceiling", {"percent": 90}) == ("core", ["usage", "ceiling", "all", "90", "--from-board"])
    assert BS.build("ceiling", {"percent": 87.5})[1][3] == "87.5"
    for bad in ({}, {"percent": 0}, {"percent": 101}, {"percent": "90"}, {"percent": True}, {"percent": "none"}):
        with pytest.raises(BS.BadRequest):
            BS.build("ceiling", bad)
