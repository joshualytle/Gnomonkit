"""The model cost report: weighted cost per model per limit window, each model's share of the window, measured
and estimated figures labelled, and a flag for a model that uses the limit faster than its price suggests.

Synthetic data only: made-up transcripts and samples under pytest's tmp_path; every number is invented.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (str(CORE), str(CORE / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import limit_meter as M  # noqa: E402
import gnomonkit  # noqa: E402

OPUS, SONNET, FABLE = "claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"   # 20, 10, 40 USD per M output
T0 = 1_749_999_960.0
RESET = T0 + 3 * 86400


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")) or k == "CLAUDE_CONFIG_DIR":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return tmp_path / "gk"


@pytest.fixture
def projects(tmp_path):
    p = tmp_path / "claude-config" / "projects" / "c--work-alpha"
    p.mkdir(parents=True)
    return p


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def turn(mid, t, out, model=OPUS):
    return json.dumps({"type": "assistant", "cwd": "/work/alpha", "timestamp": iso(t),
                       "message": {"id": mid, "role": "assistant", "model": model, "content": [],
                                   "usage": {"input_tokens": 0, "output_tokens": out}}})


def write(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("".join(x + "\n" for x in lines))


def sample(at, pct, kind="seven_day", resets=RESET):
    return {"v": 1, "at": at, "sid": "s", "windows": {kind: {"pct": pct, "resets": resets}}, "use": {}}


def test_cost_and_share_per_model_per_window_with_labels(projects):
    write(projects / "sess-a.jsonl", [turn("a", T0 + 60, 1_500_000), turn("a", T0 + 61, 1_500_000)])   # 30, once
    write(projects / "sess-a" / "subagents" / "agent-1.jsonl", [turn("b", T0 + 120, 1_000_000, SONNET)])  # 10
    write(projects / "sess-b.jsonl", [turn("old", RESET - 8 * 86400, 1_000_000)])        # before this window
    r = M.model_report([sample(T0, 10), sample(T0 + 3600, 30)], projects=str(projects.parent))
    (w,) = r["windows"]
    assert w["kind"] == "seven_day" and w["bounds"] == "measured" and w["pct"] == 30.0
    assert w["pct_source"] == "measured"
    models = {m["model"]: m for m in w["models"]}
    assert models[OPUS]["usd"] == pytest.approx(30.0) and models[OPUS]["share"] == pytest.approx(0.75)
    assert models[SONNET]["usd"] == pytest.approx(10.0) and models[SONNET]["share"] == pytest.approx(0.25)
    assert models[OPUS]["pct"] == pytest.approx(22.5) and models[OPUS]["pct_source"] == "estimated"
    assert w["usd_source"] == "estimated"          # list-price weighting, not a bill
    assert [m["model"] for m in w["models"]] == [OPUS, SONNET]      # largest first


def test_each_window_kind_and_reset_is_its_own_window(projects):
    write(projects / "sess-a.jsonl", [turn("a", T0 + 60, 1_000_000), turn("b", T0 + 7 * 3600, 1_000_000)])
    five1, five2 = T0 + 4 * 3600, T0 + 9 * 3600
    ss = [sample(T0, 1), sample(T0 + 30, 2, "five_hour", five1), sample(T0 + 6 * 3600, 3),
          sample(T0 + 6 * 3600 + 30, 1, "five_hour", five2)]
    r = M.model_report(ss, projects=str(projects.parent))
    keys = [(w["kind"], w["end"]) for w in r["windows"]]
    assert keys == [("five_hour", five1), ("five_hour", five2), ("seven_day", RESET)]
    usd = {(w["kind"], w["end"]): sum(m["usd"] for m in w["models"]) for w in r["windows"]}
    assert usd[("five_hour", five1)] == pytest.approx(20.0)     # a: inside five1's 5 hours
    assert usd[("five_hour", five2)] == pytest.approx(20.0)     # b
    assert usd[("seven_day", RESET)] == pytest.approx(40.0)


def test_without_samples_the_windows_are_estimated_utc_weeks(projects):
    write(projects / "sess-a.jsonl", [turn("a", T0 + 60, 1_000_000)])
    r = M.model_report([], projects=str(projects.parent), since=T0 - 86400, now=T0 + 3600)
    (w,) = [w for w in r["windows"] if w["models"]]
    assert w["bounds"] == "estimated" and w["pct"] is None and w["pct_source"] is None
    assert w["models"][0]["pct"] is None


def test_a_model_using_the_limit_faster_than_its_price_is_flagged(projects):
    # Opus stretches: 20 USD per 1%. Fable stretches: 40 USD of list price per 4%: 10 USD per 1%, half the
    # baseline, so it uses the limit faster than its price suggests.
    lines, ss, pct, t = [], [sample(T0, 0)], 0, T0
    for i in range(4):
        lines.append(turn("o%d" % i, t + 60, 1_000_000))
        t += 3600
        pct += 1
        ss.append(sample(t, pct))
    for i in range(4):
        lines.append(turn("f%d" % i, t + 60, 1_000_000, FABLE))
        t += 3600
        pct += 4
        ss.append(sample(t, pct))
    write(projects / "sess-a.jsonl", lines)
    r = M.model_report(ss, projects=str(projects.parent))
    flags = {f["model"]: f for f in r["flags"]}
    assert set(flags) == {FABLE} and flags[FABLE]["window"] == "seven_day"
    assert flags[FABLE]["usd_per_pct"] == pytest.approx(10.0) and flags[FABLE]["n"] == 4


def test_too_few_stretches_raise_no_flag(projects):
    write(projects / "sess-a.jsonl", [turn("o", T0 + 60, 1_000_000), turn("f", T0 + 3700, 1_000_000, FABLE)])
    r = M.model_report([sample(T0, 0), sample(T0 + 3600, 1), sample(T0 + 7200, 5)], projects=str(projects.parent))
    assert r["flags"] == []


def test_models_command_prints_windows_labels_and_json(home, projects, capsys):
    write(projects / "sess-a.jsonl", [turn("a", T0 + 60, 1_000_000)])
    os.makedirs(os.path.dirname(M.samples_path()), exist_ok=True)
    with open(M.samples_path(), "w", encoding="utf-8") as fh:
        for s in (sample(T0, 3), sample(T0 + 3600, 4)):
            fh.write(json.dumps(s) + "\n")
    assert gnomonkit.main(["meter", "models", "--days", "0"]) == 0
    out = capsys.readouterr().out
    assert "7-day" in out and OPUS in out and "measured" in out and "estimated" in out and "100%" in out
    assert gnomonkit.main(["meter", "models", "--days", "0", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["windows"][0]["models"][0]["model"] == OPUS
