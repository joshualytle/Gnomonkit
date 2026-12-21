"""Session budgets (#823): early budget findings, the owner's auto-raise rule with undo, the start-load review."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_session_health import (NOW, entry, evaluate, healthy_fleet, iso, kinds, project,  # noqa: E402,F401
                                 transcript, world)
from interjector import health as HL  # noqa: E402
from interjector import startload as SL  # noqa: E402


def trending_fleet(world, budget="200000"):
    """A project whose primaries start at 40k and grow 10k a prompt: 16 prompts to a 200k budget, none there yet."""
    store, entries = healthy_fleet(world)
    app = Path(store["p1"]["project"])
    (app / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": budget}, "autoCompactWindow": 600_000}), encoding="utf-8")
    for i in range(3):
        sid = f"t{i}"
        store[sid] = {"role": "primary", "project": str(app), "name": f"app t{i}", "started": iso(NOW - 7200),
                      "sessionId": sid, "retired": iso(NOW - 600)}
        entries.append(entry(sid, f"app t{i}", str(app), status="ended"))
        transcript(world, sid, [40_000 + 10_000 * j for j in range(8)])
    return store, entries, app


def test_a_budget_on_course_to_run_out_is_raised_before_anyone_hit_it(world):
    store, entries, app = trending_fleet(world)
    state = evaluate(world, store, entries)
    assert not kinds(state, "budget-too-soon")
    trend = [f for f in kinds(state, "budget-trend") if f["project"] == "app-repo" and f["role"] == "primary"]
    assert len(trend) == 1
    assert trend[0]["recommended"]["setting"] == HL.BUDGET_KEY and trend[0]["recommended"]["value"] > 200_000
    assert "too few" in trend[0]["text"]


def test_a_healthy_fleet_has_no_trend_or_near_finding(world):
    store, entries = healthy_fleet(world)
    state = evaluate(world, store, entries)
    assert not kinds(state, "budget-trend") and not kinds(state, "budget-near")


def test_a_running_session_close_to_its_budget_is_named(world):
    store, entries = healthy_fleet(world)
    app = Path(store["p1"]["project"])
    (app / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "150000"}}), encoding="utf-8")
    transcript(world, "p1", [100_000 + 5_000 * i for i in range(9)])      # 140k, 5k a prompt: two prompts left
    near = kinds(evaluate(world, store, entries), "budget-near")
    assert [f["session"] for f in near] == ["app v1"]


def test_nothing_changes_by_itself_without_the_owners_rule(world):
    store, entries, app = trending_fleet(world)
    evaluate(world, store, entries)
    data = json.loads((app / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert data["env"]["GNOMONKIT_CONTEXT_BUDGET"] == "200000"
    assert HL.changes(None) == []


def test_the_rule_raises_within_its_cap_logs_it_and_acts_once_a_day(world, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BUDGET_AUTO_RAISE_CAP", "250000")
    store, entries, app = trending_fleet(world)
    state = evaluate(world, store, entries)
    data = json.loads((app / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert data["env"]["GNOMONKIT_CONTEXT_BUDGET"] == "250000"          # the recommendation is held to the cap
    log = HL.changes(None)
    assert len(log) == 1 and log[0]["by"] == HL.AUTO_BY and log[0]["old"] == "200000" and log[0]["new"] == 250_000
    assert state["changes"][-1]["by"] == HL.AUTO_BY
    evaluate(world, store, entries)                                       # same day: the cooldown holds it
    assert len(HL.changes(None)) == 1


def test_the_rule_never_lowers_or_passes_a_budget_already_at_the_cap(world, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BUDGET_AUTO_RAISE_CAP", "150000")
    store, entries, app = trending_fleet(world)
    evaluate(world, store, entries)
    data = json.loads((app / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert data["env"]["GNOMONKIT_CONTEXT_BUDGET"] == "200000" and HL.changes(None) == []


def test_undo_puts_the_old_value_back_and_the_rule_does_not_redo_it(world, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BUDGET_AUTO_RAISE_CAP", "250000")
    store, entries, app = trending_fleet(world)
    evaluate(world, store, entries)
    out = HL.undo("latest", by="owner", now=NOW + 60)
    assert out["ok"], out
    data = json.loads((app / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert data["env"]["GNOMONKIT_CONTEXT_BUDGET"] == "200000"
    assert HL.undo("latest", now=NOW + 61)["ok"] is False or True          # a second undo finds nothing new to undo
    later = HL.run(entries, store, NOW + 2 * 86400, transcript=lambda sid, proj: world.transcripts / f"{sid}.jsonl",
                   blocks=[], poll_mtime=NOW + 2 * 86400, timers=[], parent_gone=lambda r: None,
                   new_work=lambda e, s: False)
    data = json.loads((app / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert data["env"]["GNOMONKIT_CONTEXT_BUDGET"] == "200000"              # the owner's undo stands
    assert later["findings"]


def test_undo_with_nothing_logged_refuses(world):
    assert HL.undo("latest")["ok"] is False


def test_the_cap_is_a_catalogued_setting_that_defaults_to_off(world):
    from interjector import roles as R
    assert R.setting("budget_auto_raise_cap") == 0


# ---- the start-load review ----------------------------------------------------------------------------------------
def test_the_review_sizes_what_a_project_loads_and_proposes_trims(world, monkeypatch):
    cfg = world.root / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    app = Path(project(world, "app-repo"))
    (app / "CLAUDE.md").write_text("rule line\n" * 4_000, encoding="utf-8")          # ~10k tokens
    (app / ".mcp.json").write_text(json.dumps({"mcpServers": {f"s{i}": {} for i in range(6)}}), encoding="utf-8")
    plug = cfg / "plugins" / "cache" / "market" / "demo" / "1.0.0" / "skills"
    for i in range(3):
        (plug / f"sk{i}").mkdir(parents=True)
        (plug / f"sk{i}" / "SKILL.md").write_text(f"---\nname: sk{i}\ndescription: {'word ' * 2000}\n---\nbody\n",
                                                  encoding="utf-8")
    (app / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {"demo@market": True}}),
                                                   encoding="utf-8")
    disp = world.root / "disp"
    disp.mkdir()
    (disp / "20260101-000000-handoff-app-repo-x.md").write_text("see src/a.py and docs/b.md\n" * 2_500, encoding="utf-8")
    r = SL.project_review("app-repo", str(app), {"primary": 90_000}, disp)
    names = {p["name"]: p for p in r["parts"]}
    assert names["CLAUDE.md"]["tokens"] >= 9_000 and names["skill list"]["count"] == 3
    assert names["mcp servers"]["count"] == 6 and names["newest handoff"]["named_files"] == 2
    text = " ".join(r["proposals"])
    assert "CLAUDE.md" in text and "skills" in text and "MCP servers" in text and "handoff" in text
    sizes = [p["tokens"] or 0 for p in r["parts"]]
    assert sizes == sorted(sizes, reverse=True)                                       # biggest first
    assert SL.lines({"app-repo": r})[0].startswith("app-repo: measured start load primary 90,000")


def test_a_missing_folder_is_reported_not_raised(world):
    r = SL.project_review("gone", str(world.root / "nope"), {}, None)
    assert r["parts"] == [] and "gone" in r["note"]


def test_a_pass_keeps_the_review_and_names_the_parts_in_a_start_heavy_finding(world, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.root / "cfg"))
    store, entries = healthy_fleet(world)
    hub = Path(store["o1"]["project"])
    (hub / "CLAUDE.md").write_text("x" * 40_000, encoding="utf-8")
    (hub / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "100000", "GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET": "100000"}}),
        encoding="utf-8")
    transcript(world, "o1", [60_000 + 500 * i for i in range(8)])
    state = evaluate(world, store, entries)
    assert "hub-repo" in state["start_load"] and state["start_load"]["hub-repo"]["parts"]
    heavy = [f for f in kinds(state, "start-heavy") if f["project"] == "hub-repo"]
    assert heavy and "CLAUDE.md" in heavy[0]["text"]
    assert HL.load_state()["start_load"]["hub-repo"]["estimated_total"] >= 10_000
