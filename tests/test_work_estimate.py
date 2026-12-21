"""gnomonkit work estimate and work size: usage estimates learned from a synthetic cost ledger.

Synthetic data only: made-up repositories and costs (tests/cost_fixtures.py), a fake `gh` and a temporary
GNOMONKIT_HOME. The plan rate is set by writing the limit meter's rate cache in that temporary home.
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "plugins", "core"))
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "plugins", "core", "hooks"))
sys.path.insert(0, ROOT)

import cost_fixtures as F  # noqa: E402
import limit_meter  # noqa: E402
from gnomonkit_cmds import _plan as P  # noqa: E402
from gnomonkit_cmds import _work_cost as K  # noqa: E402
from gnomonkit_cmds import _work_estimate as E  # noqa: E402
from test_work_items import REPO, body, cli, gh  # noqa: E402,F401

OTHER = "example-org/other-app"


def write_ledger(records):
    path = K.ledger_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


def set_rate(usd_per_pct, source="measured"):
    path = limit_meter.rate_cache_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"kind": "seven_day", "at": time.time(), "usd_per_pct": usd_per_pct, "p25": None, "p75": None,
                   "n": 4, "source": source}, fh)


def history(n_small=6, n_large=6):
    """Small items in REPO cost 1..n, large ones in OTHER cost 10x more."""
    recs = [F.ledger_record("%s#%d" % (REPO, 100 + i), 1.0 + i, size="S") for i in range(n_small)]
    recs += [F.ledger_record("%s#%d" % (OTHER, 200 + i), 10.0 * (1 + i), size="L") for i in range(n_large)]
    return recs


def item(gh, number, size=None, milestone=None):
    text = P.set_item_size(body(), size) if size else body()
    gh.issue(REPO, number, "Synthetic open item %d" % number, text, labels=("gk:work", "gk:open"))
    if milestone:
        data = gh.load()
        data["repos"][REPO]["issues"][str(number)]["milestone"] = {"number": 1, "title": milestone}
        gh.save(data)


# ---- the method ------------------------------------------------------------------------------------
def test_reference_class_shrinks_toward_wider_classes():
    pool = E.finished({r["ref"].lower(): dict(r, usd=r["sessions"][next(iter(r["sessions"]))]["usd"])
                       for r in history()})
    small = E.estimate(pool, REPO, "S")
    large = E.estimate(pool, REPO, "L")
    assert small["state"] == large["state"] == "measured"
    assert small["usd"]["median"] < large["usd"]["median"]
    # 6 of the same repository and size: weight 6/11, so the estimate sits between the class and everything
    allmed = E._quantile([float(r["usd"]) for r in pool], 0.5)
    assert 3.5 < small["usd"]["median"] < allmed
    assert small["reference_class"] == "same repository and size" and small["n"] == 6
    assert small["usd"]["p25"] <= small["usd"]["median"] <= small["usd"]["p75"]


def test_too_few_finished_items_gives_no_number():
    pool = [dict(r, usd=2.0) for r in history(2, 1)]
    e = E.estimate(pool, REPO, "S")
    assert e["state"] == "too few" and "usd" not in e
    assert E.text(e).startswith("too few finished items to estimate")


def test_milestone_sum_is_resampled_with_a_wider_band_than_one_item():
    pool = [dict(r, usd=r["sessions"][next(iter(r["sessions"]))]["usd"]) for r in history()]
    one = E.estimate(pool, REPO, "S")
    m = E.milestone(pool, [{"repo": REPO, "size": "S"}] * 4)
    assert m["state"] == "measured"
    assert 3 * one["usd"]["median"] < m["usd"]["median"] < 5 * one["usd"]["median"]
    assert m["usd"]["p75"] - m["usd"]["p25"] > one["usd"]["p75"] - one["usd"]["p25"]
    assert E.milestone(pool, [])["state"] == "empty"


def test_leave_one_out_check_reports_error_and_coverage():
    pool = [dict(r, usd=r["sessions"][next(iter(r["sessions"]))]["usd"]) for r in history()]
    c = E.check(pool)
    assert c["n"] == len(pool)
    assert c["median_ratio_error"] >= 1.0 and 0 <= c["inside_middle_half"] <= 1
    assert "measured error" in E.error_text(c)


def test_rate_sources_measured_carried_none(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    assert limit_meter.usd_per_percent(samples=[], carry={}, cache=False)["source"] == "none"
    r = limit_meter.usd_per_percent(samples=[], carry={"ratio": 0.5}, cache=False)
    assert r["source"] == "carried" and r["usd_per_pct"] == 2.0


# ---- the commands ----------------------------------------------------------------------------------
def test_estimate_measured_with_plan_percent(gh, capsys):
    write_ledger(history())
    set_rate(2.0)
    item(gh, 7, size="S")
    rc, out, err = cli(capsys, "estimate", "7", "--repo", REPO, "--json")
    assert rc == 0, err
    data = json.loads(out)
    e = data["items"][0]["estimate"]
    assert e["state"] == "measured" and e["rate_source"] == "measured" and e["no_size"] is False
    assert abs(e["pct"]["median"] - e["usd"]["median"] / 2.0) < 0.01
    assert data["calibration"]["n"] == 12
    rc, out, _ = cli(capsys, "estimate", "7", "--repo", REPO)
    assert "of the week, rate measured" in out and "measured error" in out


def test_estimate_without_a_rate_is_usd_only_and_without_size_is_marked(gh, capsys):
    write_ledger(history())
    set_rate(None, source="none")
    item(gh, 7)
    rc, out, err = cli(capsys, "estimate", "7", "--repo", REPO, "--json")
    assert rc == 0, err
    e = json.loads(out)["items"][0]["estimate"]
    assert e["pct"] is None and e["rate_source"] == "none" and e["no_size"] is True
    assert e["reference_class"] == "same repository, any size"
    rc, out, _ = cli(capsys, "estimate", "7", "--repo", REPO)
    assert "USD only" in out and "no size" in out


def test_estimate_with_too_few_items(gh, capsys):
    write_ledger(history(2, 1))
    item(gh, 7, size="S")
    rc, out, _ = cli(capsys, "estimate", "7", "--repo", REPO)
    assert rc == 0 and "too few finished items to estimate" in out and "error not measured yet" in out


def test_milestone_estimate_and_check_commands(gh, capsys):
    write_ledger(history())
    set_rate(2.0)
    data = gh.load()
    data["repos"][REPO]["milestones"] = [{"number": 1, "title": "beta: Beta", "state": "open", "description": ""}]
    gh.save(data)
    item(gh, 7, size="S", milestone="beta: Beta")
    item(gh, 8, milestone="beta: Beta")
    rc, out, err = cli(capsys, "estimate", "--milestone", "beta", "--repo", REPO, "--json")
    assert rc == 0, err
    d = json.loads(out)
    assert d["estimate"]["state"] == "measured" and d["estimate"]["no_size"] == 1 and len(d["items"]) == 2
    rc, out, _ = cli(capsys, "estimate", "--check", "--json")
    assert rc == 0 and json.loads(out)["n"] == 12


def test_size_sets_and_clears_the_body_line(gh, capsys):
    item(gh, 7)
    rc, out, err = cli(capsys, "size", "7", "m", "--repo", REPO)
    assert rc == 0, err
    assert P.item_size(gh.load()["repos"][REPO]["issues"]["7"]["body"]) == "M"
    rc, out, _ = cli(capsys, "size", "7", "M", "--repo", REPO, "--json")
    assert json.loads(out)["changed"] is False
    rc, out, _ = cli(capsys, "size", "7", "none", "--repo", REPO)
    assert P.item_size(gh.load()["repos"][REPO]["issues"]["7"]["body"]) is None


def test_new_with_size(gh, capsys):
    rc, out, err = cli(capsys, "new", "Sized item", "--goal", "g.", "--done-when", "d.", "--size", "l",
                       "--repo", REPO, "--json")
    assert rc == 0, err
    n = str(json.loads(out)["number"])
    assert P.item_size(gh.load()["repos"][REPO]["issues"][n]["body"]) == "L"
