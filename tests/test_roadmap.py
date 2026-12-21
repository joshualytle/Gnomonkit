"""gnomonkit work roadmap and gnomonkit work week: products, milestones, projections, picks and the verdict.

Synthetic data only: made-up repositories, items and costs, a fake `gh`, a temporary GNOMONKIT_HOME, and the
plan meter and usage allocation replaced in-process (never a real file).
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "plugins", "core"))
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "plugins", "core", "hooks"))
sys.path.insert(0, ROOT)

import pytest  # noqa: E402

import cost_fixtures as F  # noqa: E402
import gk_usage as U  # noqa: E402
from gnomonkit_cmds import _plan as P  # noqa: E402
from gnomonkit_cmds import _roadmap as R  # noqa: E402
from gnomonkit_cmds import _work_cost as K  # noqa: E402
from gnomonkit_cmds import _work_source as W  # noqa: E402
from test_work_estimate import history, set_rate, write_ledger  # noqa: E402
from test_work_items import REPO, body, cli, gh  # noqa: E402,F401

DAY = 86400.0
TOKEN = "synthetic-board-token-" + "x" * 8


@pytest.fixture
def plan(monkeypatch):
    """A plan meter reading (40% used, resetting in 3 days) and no allocation file, in-process."""
    state = {"pct": 40.0, "resets": round((time.time() + 3 * DAY) / 60) * 60.0, "alloc": None}

    def meter(now=None, path=None):
        return {"seven_day": {"pct": state["pct"], "resets": state["resets"], "at": time.time()}} \
            if state["pct"] is not None else {}

    def load(path=None):
        return state["alloc"] or U.Alloc("synthetic", "missing")
    monkeypatch.setattr(U, "read_meter", meter)
    monkeypatch.setattr(U, "load", load)
    return state


def milestone(gh, number, title, due_days=None, state="open"):
    data = gh.load()
    ms = data["repos"][REPO].setdefault("milestones", [])
    ms.append({"number": number, "title": title, "state": state, "description": "",
               "due_on": F.iso(time.time() + due_days * DAY) if due_days is not None else None})
    gh.save(data)


def item(gh, number, size=None, milestone_title=None, state="open", comments=(), blocked_by=()):
    text = body()
    if size:
        text = P.set_item_size(text, size)
    if blocked_by:
        text = P.set_item_plan(text, blocked_by, ())
    gh.issue(REPO, number, "Synthetic item %d" % number, text,
             labels=("gk:work", "gk:" + state) if state != "closed" else ("gk:work",),
             state="CLOSED" if state == "closed" else "OPEN", comments=comments)
    data = gh.load()
    i = data["repos"][REPO]["issues"][str(number)]
    if milestone_title:
        i["milestone"] = {"title": milestone_title}
    if state == "closed":
        i["closedAt"] = F.iso(time.time() - 8 * DAY)
    gh.save(data)


def board_env(monkeypatch, gh, token=TOKEN):
    path = os.path.join(str(gh.home), "interjector", "board_token")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(TOKEN)
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", token)


def seeded(gh, plan):
    write_ledger(history() + [F.ledger_record("%s#30" % REPO, 4.0, size="S", closed_days_ago=8)])
    set_rate(2.0)
    milestone(gh, 1, "alpha: First", due_days=20)
    milestone(gh, 2, "Later things", due_days=60)
    item(gh, 10, "S", "alpha: First")
    item(gh, 11, None, "alpha: First", state="active",
         comments=[{"body": "Claimed.\n\n" + W.marker("claim", "synthetic:abcd1234", "abcd1234", "lab-box")}])
    item(gh, 12, "M", "Later things", blocked_by=(10,))
    item(gh, 13, "S")
    item(gh, 30, "S", "alpha: First", state="closed")


# ---- the roadmap -------------------------------------------------------------------------------------
def test_roadmap_shows_milestones_in_order_with_items_estimates_and_projection(gh, capsys, plan):
    seeded(gh, plan)
    rc, out, err = cli(capsys, "roadmap", "--repo", REPO, "--json")
    assert rc == 0, err
    rm = json.loads(out)
    assert rm["week"]["source"] == "plan window" and rm["unreadable"] == []
    p = rm["products"][0]
    assert p["repo"] == REPO and p["basis"] == "even split" and p["weekly_pct"] == 100.0
    assert [m["title"] for m in p["milestones"]] == ["alpha: First", "Later things"]
    first, later = p["milestones"]
    assert first["plan"] == "alpha" and first["due"] and first["estimate"]["state"] == "measured"
    rows = {i["number"]: i for i in first["items"]}
    assert rows[11]["holder"] == "synthetic:abcd1234" and rows[11]["estimate"]["no_size"] is True
    assert rows[10]["size"] == "S" and rows[10]["estimate"]["rate_source"] == "measured"
    assert later["items"][0]["blockers"] == [10]
    assert first["timeline"]["projected"] is True and first["timeline"]["projected_week"]
    assert [i["number"] for i in p["unplanned"]["items"]] == [13]
    assert sum(h["closed"] for h in p["history"]) == 1 and sum(h["usd"] for h in p["history"]) == 4.0
    assert "measured error" in rm["error_text"]
    rc, out, _ = cli(capsys, "roadmap", "--repo", REPO)
    assert "alpha: First [open]" in out and "projected week of" in out and "no milestone: 1 open" in out


def test_roadmap_with_a_usage_share_and_no_rate(gh, capsys, plan):
    seeded(gh, plan)
    set_rate(None, source="none")
    folder = os.path.join(str(gh.home), "synthetic-folder")
    os.makedirs(folder)
    plan["alloc"] = U.Alloc("synthetic", "ok", {"version": 1, "budget": {"weekly": 50, "unit": "plan"},
                                                "project": [{"folder": folder, "share": 40}]})
    cap = R.capacities([{"repo": REPO, "folders": [folder]}, {"repo": "example-org/b", "folders": []}],
                       plan["alloc"], {"usd_per_pct": None})
    assert cap[REPO.lower()] == {"weekly_pct": 20.0, "basis": "share", "text": cap[REPO.lower()]["text"]}
    assert cap["example-org/b"]["basis"] == "even split" and cap["example-org/b"]["weekly_pct"] == 80.0
    rc, out, _ = cli(capsys, "roadmap", "--repo", REPO, "--json")
    m = json.loads(out)["products"][0]["milestones"][0]
    assert m["estimate"]["pct"] is None and m["timeline"]["projected"] is False and m["timeline"]["why"]


def test_roadmap_with_too_few_finished_items(gh, capsys, plan):
    item(gh, 10, "S")
    rc, out, _ = cli(capsys, "roadmap", "--repo", REPO)
    assert rc == 0 and "too few finished items to estimate" in out


def test_an_unreadable_repository_is_named_and_a_cached_copy_is_used(gh, capsys, plan):
    seeded(gh, plan)
    rc, out, _ = cli(capsys, "roadmap", "--repo", "example-org/missing-repo", "--json")
    assert rc == 0
    rm = json.loads(out)
    assert rm["unreadable"][0]["repo"] == "example-org/missing-repo" and rm["products"] == []
    cli(capsys, "roadmap", "--repo", REPO, "--json")
    data = gh.load()
    gone = data["repos"].pop(REPO)
    gh.save(data)
    rc, out, _ = cli(capsys, "roadmap", "--repo", REPO, "--json")      # within the cache time: no read at all
    assert json.loads(out)["products"][0]["stale"] is False
    rc, out, _ = cli(capsys, "roadmap", "--repo", REPO, "--fresh", "--json")
    rm = json.loads(out)
    assert rm["products"][0]["stale"] is True and rm["unreadable"][0]["showing"]
    data["repos"][REPO] = gone
    gh.save(data)


def test_products_come_from_settings_and_folders(gh, monkeypatch, plan, tmp_path):
    a, b = tmp_path / "app-a", tmp_path / "app-b"
    a.mkdir()
    b.mkdir()
    monkeypatch.setenv("GNOMONKIT_DISPATCH_PLAN_PROJECTS", str(a))
    remotes = {str(a): "example-org/app-a", str(b): "example-org/app-b"}
    monkeypatch.setattr(R, "repo_of_folder", lambda f: remotes.get(str(f)))
    os.makedirs(os.path.join(str(gh.home), "dispatch"), exist_ok=True)
    with open(os.path.join(str(gh.home), "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
        json.dump({"s1": {"project": str(b), "started": "2026-01-01T00:00:00Z"},
                   "s2": {"project": str(a), "started": "2026-01-02T00:00:00Z"}}, fh)
    got = R.products(U.Alloc("synthetic", "missing"))
    assert [p["repo"] for p in got] == ["example-org/app-a", "example-org/app-b"]
    assert got[0]["sources"] == ["plan_projects", "sessions"]


# ---- the week ----------------------------------------------------------------------------------------
def test_pick_is_refused_for_an_agent_and_nothing_is_written(gh, capsys, plan):
    rc, out, err = cli(capsys, "week", "pick", "%s#10" % REPO)
    assert rc != 0 and "refused" in err and not os.path.exists(R.picks_path())
    rc, out, err = cli(capsys, "week", "clear")
    assert rc != 0 and "refused" in err


def test_from_board_needs_the_board_token(gh, capsys, monkeypatch, plan):
    board_env(monkeypatch, gh, token="not-the-token")
    rc, out, err = cli(capsys, "week", "pick", "%s#10" % REPO, "--from-board")
    assert rc != 0 and "token" in err and not os.path.exists(R.picks_path())


def test_week_picks_priced_against_the_plan_with_a_verdict(gh, capsys, monkeypatch, plan):
    seeded(gh, plan)
    board_env(monkeypatch, gh)
    rc, out, err = cli(capsys, "week", "pick", "%s#10" % REPO, "%s#11" % REPO, "%s#30" % REPO, "--from-board")
    assert rc == 0, err
    assert "not an order" in out
    with open(R.picks_path(), encoding="utf-8") as fh:
        assert len(next(iter(json.load(fh)["weeks"].values()))["picks"]) == 3
    with open(os.path.join(str(gh.home), "work", "audit.jsonl"), encoding="utf-8") as fh:
        ev = [json.loads(x) for x in fh]
    assert ev[-1]["event"] == "week-pick" and ev[-1]["via"] == "board"
    rc, out, err = cli(capsys, "week", "show", "--json")
    assert rc == 0, err
    wv = json.loads(out)
    assert [p["ref"] for p in wv["picks"]] == ["%s#10" % REPO, "%s#11" % REPO, "%s#30" % REPO]
    closed = wv["picks"][2]
    assert closed["state"] == "closed" and closed["cost_so_far"] == 4.0
    assert wv["products"][0]["picks"] == 3 and wv["plan"]["left_pct"] == 60.0
    assert wv["verdict"] == "fits" and wv["total"]["state"] == "measured"
    plan["pct"] = 99.0
    rc, out, _ = cli(capsys, "week", "--json")
    assert json.loads(out)["verdict"] == "over"
    rc, out, _ = cli(capsys, "week")
    assert "Verdict: over" in out and "measured error" in out
    assert R.week_line(json.loads(cli(capsys, "week", "--json")[1])).startswith("Week: 3 picks")
    rc, out, err = cli(capsys, "week", "unpick", "%s#11" % REPO, "--from-board", "--json")
    assert json.loads(out)["removed"] == ["%s#11" % REPO]
    rc, out, err = cli(capsys, "week", "clear", "--from-board", "--json")
    assert len(json.loads(out)["removed"]) == 2


def test_tight_when_only_the_median_fits():
    total = {"state": "measured", "pct": {"p25": 5.0, "median": 8.0, "p75": 12.0}}
    plan = {"left_pct": 10.0, "left_to_ceiling_pct": None, "ceiling_all": None}
    assert R.verdict(total, plan)[0] == "tight"
    assert R.verdict(total, dict(plan, left_pct=20.0, left_to_ceiling_pct=7.0, ceiling_all=50))[0] == "over"
    assert R.verdict({"state": "measured", "pct": None}, plan)[0] == "unknown"
    assert R.verdict(total, {"left_pct": None, "left_to_ceiling_pct": None})[0] == "unknown"


def test_suggest_is_read_only_and_fills_in_milestone_order(gh, capsys, plan):
    seeded(gh, plan)
    rc, out, err = cli(capsys, "week", "suggest", "--repo", REPO, "--json")
    assert rc == 0, err
    s = json.loads(out)
    refs = [i["ref"] for i in s["suggested"]]
    assert refs and refs[0] == "%s#10" % REPO
    assert "%s#11" % REPO not in refs and "%s#12" % REPO not in refs     # claimed; blocked
    assert not os.path.exists(R.picks_path())
    assert s["after_pct"] <= s["left_pct"]
