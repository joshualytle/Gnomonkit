"""The session health check (interjector/health.py, `dispatch.py health-check`) on synthetic sessions only.

Every record, transcript and settings file here is made up under tmp_path: no real session, project or number.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(IJ))
sys.path.insert(0, str(IJ / "hooks"))

from interjector import board as B  # noqa: E402
from interjector import health as HL  # noqa: E402
from interjector import poll as TK  # noqa: E402

NOW = 1_800_000_000.0
DISPATCH = IJ / "skills" / "session-dispatch" / "dispatch.py"


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"


@pytest.fixture
def world(tmp_path, monkeypatch):
    for k in ("GNOMONKIT_CONTEXT_BUDGET", "CLAUDE_PLUGIN_OPTION_CONTEXT_BUDGET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "gk" / "personal.toml"))
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", "off")
    (tmp_path / "gk").mkdir()

    class W:
        root = tmp_path
        transcripts = tmp_path / "transcripts"
    W.transcripts.mkdir()
    return W


def project(world, name: str, settings: dict | None = None) -> str:
    d = world.root / "projects" / name
    (d / ".claude").mkdir(parents=True, exist_ok=True)
    if settings is not None:
        (d / ".claude" / "settings.local.json").write_text(json.dumps(settings), encoding="utf-8")
    return str(d)


def transcript(world, sid: str, ctxs: list, start: float = NOW - 3600, compact_at: int | None = None,
               compact_tokens: int = 0, model: str = "claude-test-model") -> None:
    """One prompt, then one model call with each context in `ctxs`; a compaction after call `compact_at`."""
    lines, t = [], start
    for i, ctx in enumerate(ctxs):
        t += 30
        lines.append({"type": "user", "timestamp": iso(t), "message": {"role": "user", "content": f"step {i}"}})
        t += 30
        lines.append({"type": "assistant", "timestamp": iso(t),
                      "message": {"id": f"m-{sid}-{i}", "model": model,
                                  "usage": {"input_tokens": 10, "cache_read_input_tokens": ctx - 10,
                                            "cache_creation_input_tokens": 0}}})
        if compact_at is not None and i == compact_at:
            t += 5
            lines.append({"type": "system", "subtype": "compact_boundary", "timestamp": iso(t),
                          "compactMetadata": {"trigger": "auto", "preTokens": compact_tokens or ctx}})
    (world.transcripts / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")


def entry(sid: str, name: str, cwd: str, status: str = "idle") -> dict:
    return {"id": sid, "sessionId": sid, "name": name, "cwd": cwd, "kind": "background", "status": status}


def evaluate(world, store: dict, entries: list, **kw) -> dict:
    kw.setdefault("blocks", [])
    kw.setdefault("poll_mtime", NOW)
    kw.setdefault("timers", [])
    kw.setdefault("parent_gone", lambda rec: None)
    kw.setdefault("new_work", lambda e, since: False)
    return HL.run(entries, store, NOW, transcript=lambda sid, proj: world.transcripts / f"{sid}.jsonl", **kw)


def kinds(state: dict, kind: str) -> list:
    return [f for f in state["findings"] if f["kind"] == kind]


def healthy_fleet(world):
    """Two projects, every session kind, all well inside their limits: an orchestrating primary in one, an
    ordinary primary in the other that reports to it, and a sub in each."""
    hub = project(world, "hub-repo")
    app = project(world, "app-repo")
    store = {
        "o1": {"role": "primary", "project": hub, "name": "hub v1", "started": iso(NOW - 7200), "sessionId": "o1"},
        "p1": {"role": "primary", "project": app, "name": "app v1", "started": iso(NOW - 7200), "sessionId": "p1",
               "orchestrator_id": "o1", "orchestrator": "hub v1"},
        "s1": {"role": "sub", "project": hub, "name": "sub:hub v1/fix", "parent": "hub v1", "parent_id": "o1",
               "started": iso(NOW - 3600), "sessionId": "s1", "bg": True},
        "s2": {"role": "sub", "project": app, "name": "sub:app v1/docs", "parent": "app v1", "parent_id": "p1",
               "started": iso(NOW - 3600), "sessionId": "s2", "bg": True},
    }
    for sid in store:
        transcript(world, sid, [20_000 + 1_000 * i for i in range(10)])
    entries = [entry(k, r["name"], r["project"]) for k, r in store.items()]
    return store, entries


# ---- coverage and the clean run ------------------------------------------------------------------------------
def test_every_project_and_session_kind_is_evaluated(world):
    store, entries = healthy_fleet(world)
    state = evaluate(world, store, entries)
    assert set(state["coverage"]) == {"hub-repo", "app-repo"}
    for name in ("hub-repo", "app-repo"):
        assert set(state["coverage"][name]) == set(HL.KINDS)
    assert state["coverage"]["hub-repo"][HL.ORCHESTRATOR] == {"sessions": 1, "measured": 1}
    assert state["coverage"]["app-repo"][HL.PRIMARY] == {"sessions": 1, "measured": 1}
    assert state["coverage"]["hub-repo"][HL.SUB]["measured"] == state["coverage"]["app-repo"][HL.SUB]["measured"] == 1
    k = state["projects"]["hub-repo"]["kinds"][HL.ORCHESTRATOR]
    assert k["start_median"] == 20_000 and k["growth_median"] == 1_000 and k["compactions"] == 0
    assert state["findings"] == []
    assert HL.load_state()["ran"] == NOW                         # written where the poll reads it


def test_a_clean_run_wakes_nobody_and_a_finding_wakes_once(world):
    store, entries = healthy_fleet(world)
    clean = evaluate(world, store, entries)
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], health=lambda: clean,
                clock=lambda: NOW)
    state: dict = {}
    assert t.poll(state) == [] and t.poll(state) == []
    sick = dict(clean, findings=[{"id": "window-close|app-repo|primary", "text": "app-repo: too close"}])
    t.health = lambda: sick
    assert t.poll(state) == ["health: app-repo: too close"]
    assert t.poll(state) == []                                   # reported: not news again
    t.health = lambda: None                                      # unreadable: nothing wakes, nothing is forgotten
    assert t.poll(state) == []
    t.health = lambda: sick
    assert t.poll(state) == []


def test_the_poll_runs_the_pass_only_when_it_is_due(world, monkeypatch):
    calls = []
    store, entries = healthy_fleet(world)
    HL.save_state({"ran": NOW - 60, "findings": []})
    out = HL.run_if_due(lambda: calls.append("entries") or entries, lambda: store, now=NOW)
    assert calls == [] and out["ran"] == NOW - 60
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HEALTH_EVERY_HOURS", "1")
    HL.save_state({"ran": NOW - 2 * 3600, "findings": []})
    out = HL.run_if_due(lambda: calls.append("entries") or entries, lambda: store, now=NOW, from_poll=True)
    assert calls == ["entries"] and out["from"] == "poll" and out["every_hours"] == 1.0


# ---- seeded wrong limits --------------------------------------------------------------------------------------
def test_a_compaction_point_close_to_the_budget_is_reported_with_the_value(world):
    store, entries = healthy_fleet(world)
    app = store["p1"]["project"]
    (Path(app) / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "150000"}, "autoCompactWindow": 170_000}), encoding="utf-8")
    state = evaluate(world, store, entries)
    found = kinds(state, "window-close")
    assert [f["project"] for f in found] == ["app-repo"]
    assert found[0]["recommended"] == {"setting": "autoCompactWindow", "value": 200_000}
    lim = state["projects"]["app-repo"]["limits"]
    assert lim["budget"] == 150_000 and lim["budget_source"] == "settings.local.json" and lim["compact_at"] == 170_000


def test_a_budget_reached_too_soon_is_reported_per_kind(world):
    store, entries = healthy_fleet(world)
    hub = store["o1"]["project"]
    (Path(hub) / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "100000"}}), encoding="utf-8")
    # the orchestrator grows 20k a prompt and starts heavy: it reaches 100k after four prompts, twice
    transcript(world, "o1", [50_000 + 20_000 * i for i in range(8)])
    store["o2"] = dict(store["o1"], name="hub v2", sessionId="o2", retired=iso(NOW - 600))
    transcript(world, "o2", [50_000 + 20_000 * i for i in range(8)])
    state = evaluate(world, store, entries)
    soon = kinds(state, "budget-too-soon")
    assert [(f["project"], f["role"]) for f in soon] == [("hub-repo", HL.ORCHESTRATOR)]
    assert soon[0]["recommended"]["setting"] == HL.ORCH_KEY
    assert soon[0]["recommended"]["value"] is None or soon[0]["recommended"]["value"] > 100_000
    heavy = kinds(state, "start-heavy")
    assert [(f["project"], f["role"]) for f in heavy] == [("hub-repo", HL.ORCHESTRATOR)]


def test_a_primary_replaced_too_often_is_reported(world, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HEALTH_MAX_REPLACEMENTS", "2")
    store, entries = healthy_fleet(world)
    for i in range(3):
        store[f"old{i}"] = dict(store["p1"], name=f"app v0.{i}", sessionId=f"old{i}", retired=iso(NOW - 3600 * (i + 1)))
    state = evaluate(world, store, entries)
    assert [f["project"] for f in kinds(state, "replaced-often")] == ["app-repo"]


# ---- seeded unhealthy sessions --------------------------------------------------------------------------------
def test_a_session_compacted_before_it_handed_off_is_reported(world):
    store, entries = healthy_fleet(world)
    transcript(world, "p1", [100_000, 200_000, 260_000, 40_000], compact_at=2, compact_tokens=265_000)
    state = evaluate(world, store, entries)
    f = kinds(state, "compacted-before-handoff")
    assert [x["session"] for x in f] == ["app v1"]
    assert f[0]["recommended"] == {"setting": "autoCompactWindow", "value": 300_000}


def test_an_unhealthy_session_is_reported(world):
    store, entries = healthy_fleet(world)
    # a running sub whose parent is gone, a retired primary still taking input, a primary far past its budget
    transcript(world, "p1", [200_000 + 10_000 * i for i in range(12)])
    store["r1"] = dict(store["p1"], name="app v0", sessionId="r1", retired=iso(NOW - 1800))
    transcript(world, "r1", [20_000, 21_000])
    entries.append(entry("r1", "app v0", store["p1"]["project"]))
    state = evaluate(world, store, entries, parent_gone=lambda rec: "the session that started it is no longer "
                     "running" if rec.get("sessionId") == "s2" else None,
                     new_work=lambda e, since: e.get("sessionId") == "r1")
    assert [f["session"] for f in kinds(state, "orphan-sub")] == ["sub:app v1/docs"]
    assert [f["session"] for f in kinds(state, "retired-input")] == ["app v0"]
    over = kinds(state, "over-budget")
    assert [f["session"] for f in over] == ["app v1"] and "past its budget 250k" in over[0]["text"]


def test_an_orphan_sub_finding_names_the_primary_to_hand_it_to(world):
    store, entries = healthy_fleet(world)
    app = store["p1"]["project"]
    store["r0"] = dict(store["p1"], name="app v0", sessionId="r0", retired=iso(NOW - 1800),
                       started=iso(NOW - 9000))
    store["s3"] = {"role": "sub", "project": app, "name": "sub:app v0/tests", "parent": "app v0", "parent_id": "r0",
                   "started": iso(NOW - 600), "sessionId": "s3", "bg": True}
    transcript(world, "s3", [20_000, 21_000])
    entries.append(entry("s3", "sub:app v0/tests", app))
    gone = lambda rec: "the session that started it was retired by a handoff" if rec.get("sessionId") == "s3" else None  # noqa: E731
    [f] = kinds(evaluate(world, store, entries, parent_gone=gone), "orphan-sub")
    assert f["hand_to"] == "app v1" and "hand it to app v1 (p1), the project's primary now" in f["text"]
    entries[:] = [e for e in entries if e["sessionId"] != "p1"]           # no primary of the project runs
    [f] = kinds(evaluate(world, store, entries, parent_gone=gone), "orphan-sub")
    assert f["hand_to"] is None and "no primary of app-repo runs" in f["text"]


def test_a_sub_a_handoff_moved_but_could_not_tell_is_still_reported(world):
    store, entries = healthy_fleet(world)
    store["s2"].update(carried_untold="no message grant", carried_from="app v0")   # its parent p1 runs
    [f] = kinds(evaluate(world, store, entries), "orphan-sub")
    assert f["session"] == "sub:app v1/docs" and "could not tell it (no message grant)" in f["text"]
    assert f["hand_to"] == "app v1"
    store["s2"]["done"] = iso(NOW - 60)                                            # reported done: settled
    assert kinds(evaluate(world, store, entries), "orphan-sub") == []


def test_repeated_guard_blocks_a_stopped_poller_and_a_stopped_watch_are_reported(world):
    store, entries = healthy_fleet(world)
    blocks = [{"block": "demo_guard", "rule": "r1", "session": f"s{i % 2}", "ts": NOW - 60 * i} for i in range(3)]
    blocks.append({"block": "other_guard", "rule": "x", "session": "s1", "ts": NOW})
    state = evaluate(world, store, entries, blocks=blocks, poll_mtime=NOW - 3 * 3600,
                     timers=[("usage-watch", 5, NOW - 3600), ("limit-resume", 5, NOW - 60)])
    g = kinds(state, "guard-repeats")
    assert [f["id"] for f in g] == ["guard-repeats|demo_guard|r1"] and "in 2 sessions" in g[0]["text"]
    assert [f["id"] for f in kinds(state, "poller-stopped")] == ["poller-stopped"]
    assert [f["id"] for f in kinds(state, "watch-stopped")] == ["watch-stopped|usage-watch"]
    from_poll = evaluate(world, store, entries, poll_mtime=None, from_poll=True)
    assert kinds(from_poll, "poller-stopped") == []              # the poll cannot be its own witness


def test_a_correct_refusal_repeating_is_not_reported_and_other_grant_rules_are(world):
    # A message to an ended session (unlisted-address) and a dispatch call whose caller cannot be identified
    # (dispatch-unidentified) are refusals the guard should make; only the other rules alert.
    store, entries = healthy_fleet(world)
    blocks = [{"block": "grants", "rule": rule, "session": f"s{i % 2}", "ts": NOW - i}
              for rule in ("unlisted-address", "dispatch-unidentified", "dispatch", "no-grant") for i in range(4)]
    g = kinds(evaluate(world, store, entries, blocks=blocks, poll_mtime=NOW), "guard-repeats")
    assert [f["id"] for f in g] == ["guard-repeats|grants|dispatch", "guard-repeats|grants|no-grant"]
    assert all("give it a builder" in f["text"] for f in g)


def test_the_local_report_shows_refused_call_summaries_and_nothing_served_carries_them(world, monkeypatch):
    import gk_blocks as BL
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(world.root / "blocks.jsonl"))
    marker = "demo-marker-" + "7f3a"
    old = {"ts": NOW - 300, "block": "demo_guard", "rule": "r1", "session": "s0", "target": "shell"}
    (world.root / "blocks.jsonl").write_text(json.dumps(old) + "\n", encoding="utf-8")   # a row from before
    for i in range(3):
        BL.record("demo_guard", "r1", f"s{i % 2}", "shell", now=NOW - 60 + i,
                  payload={"tool_name": "Bash", "tool_input": {"command": f"echo {marker}-{i}"}})
    store, entries = healthy_fleet(world)
    blocks = HL.recent_blocks(NOW)
    assert len(blocks) == 4                                         # the old row loads with the new ones
    state = evaluate(world, store, entries, blocks=blocks)
    (g,) = kinds(state, "guard-repeats")
    assert g["id"] == "guard-repeats|demo_guard|r1" and "refused 4 calls" in g["text"]
    text = "\n".join(HL.lines(HL.view(state, now=NOW + 60)))
    assert f"recent: `Bash: echo {marker}-2` | `Bash: echo {marker}-1` | `Bash: echo {marker}-0`" in text
    # Never in what leaves the machine: the findings, health.json, the board, the app's JSON, session wake-ups.
    served = [json.dumps(state), HL.state_path().read_text(encoding="utf-8"),
              json.dumps(HL.view(state, now=NOW + 60), default=str), B._health_section(HL.view(state, now=NOW)),
              json.dumps(HL.api(state, now=NOW, ceiling_of=lambda f: None), default=str),
              json.dumps(HL.poll_findings(state), default=str)]
    assert all(marker not in s for s in served)


def test_the_local_report_has_no_examples_for_old_rows_or_other_findings(world):
    assert HL.block_examples({"id": "guard-repeats|demo_guard|r1"}, NOW) == []      # the log is off here
    assert HL.block_examples({"id": "poller-stopped"}, NOW) == []
    assert HL.block_examples(None, None) == []


def test_the_correct_refusals_hold_when_the_block_module_cannot_be_imported(monkeypatch):
    import gk_blocks
    want = HL._correct_refusals()
    assert want == gk_blocks.CORRECT_REFUSALS
    monkeypatch.setitem(sys.modules, "gk_blocks", None)          # makes `import gk_blocks` raise ImportError
    assert HL._correct_refusals() == want


def test_a_format_guard_is_reported_as_a_rule_to_tell_sessions_not_a_bug(world):
    store, entries = healthy_fleet(world)
    blocks = [{"block": "heredoc", "rule": "backslash", "session": f"s{i}", "ts": NOW - i} for i in range(4)]
    g = kinds(evaluate(world, store, entries, blocks=blocks, poll_mtime=NOW), "guard-repeats")
    assert len(g) == 1 and "format rule" in g[0]["text"] and "give it a builder" not in g[0]["text"]


def test_an_ended_session_older_than_the_window_is_left_out(world):
    store, entries = healthy_fleet(world)
    store["gone"] = dict(store["p1"], name="app v-old", sessionId="gone", started=iso(NOW - 30 * 86400))
    state = evaluate(world, store, entries)
    assert state["sessions"] == 4


# ---- applying a recommendation, and the board -----------------------------------------------------------------
def test_apply_writes_the_recommended_value_backs_up_and_logs(world):
    store, entries = healthy_fleet(world)
    app = Path(store["p1"]["project"])
    (app / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "150000", "KEEP": "1"}, "autoCompactWindow": 170_000}), encoding="utf-8")
    evaluate(world, store, entries)
    out = HL.apply("window-close|app-repo|primary", by="hub v1", now=NOW)
    assert out["ok"], out
    data = json.loads((app / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert data["autoCompactWindow"] == 200_000 and data["env"] == {"GNOMONKIT_CONTEXT_BUDGET": "150000", "KEEP": "1"}
    assert list((app / ".claude").glob("settings.local.json.*.bak"))
    log = HL.changes()
    assert log[-1]["setting"] == "autoCompactWindow" and log[-1]["old"] == 170_000 and log[-1]["new"] == 200_000
    assert HL.apply("no-such-finding")["ok"] is False


def test_apply_refuses_a_finding_with_no_value(world):
    store, entries = healthy_fleet(world)
    evaluate(world, store, entries, poll_mtime=None)
    assert HL.apply("poller-stopped")["ok"] is False


def test_the_board_shows_last_run_findings_limits_and_changes(world):
    store, entries = healthy_fleet(world)
    app = Path(store["p1"]["project"])
    (app / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "150000"}, "autoCompactWindow": 170_000}), encoding="utf-8")
    evaluate(world, store, entries)
    HL.apply("window-close|app-repo|primary", by="hub v1", now=NOW)
    state = evaluate(world, store, entries)
    v = HL.view(state, now=NOW + 120)
    assert v["ago"] == "2 min ago" and {p["project"] for p in v["projects"]} == {"hub-repo", "app-repo"}
    assert v["changes"] and v["changes"][-1]["new"] == 200_000
    html = B._health_section(v)
    assert "Health check" in html and "hub-repo" in html and "app-repo" in html and "200k" in html
    text = "\n".join(HL.lines(v))
    assert "all healthy" in text and "changed" in text
    assert "No run yet" in B._health_section({"ran": None})


def _dispatch():
    spec = importlib.util.spec_from_file_location("dispatch_health_test", DISPATCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_command_shows_the_status_and_the_poll_registers_the_timer_once(world, monkeypatch, capsys):
    D = _dispatch()
    HL.save_state({"ran": NOW, "every_hours": 4, "findings": [{"id": "x", "text": "demo finding"}], "projects": {}})
    assert D.main(["health-check", "--status"]) == 0
    assert "demo finding" in capsys.readouterr().out
    monkeypatch.delenv("GNOMONKIT_DISPATCH_HEALTH_TIMER", raising=False)     # conftest turns it off for every test
    installs = []
    monkeypatch.setattr(D, "install_health_timer", lambda dry_run, remove=False, platform=None: installs.append(1) or 0)
    monkeypatch.setattr(D, "health_timer_installed", lambda: bool(installs))
    D.ensure_health_timer()
    D.ensure_health_timer()
    assert installs == [1]
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HEALTH_TIMER", "off")
    installs.clear()
    D.ensure_health_timer()
    assert installs == []


def test_the_timer_install_is_a_scheduled_task_on_windows(world, capsys):
    D = _dispatch()
    assert D.install_health_timer(dry_run=True, platform="win32") == 0
    out = capsys.readouterr().out
    assert HL.TASK_NAME in out and "every 60 min" in out


# ---- the shared orchestrator rule, and the orchestrator budget in force -------------------------------------
def test_the_shared_rule_answers_context_watch_and_degrades_to_no(world, tmp_path):
    import gk_orchestrator as GO
    store, _ = healthy_fleet(world)
    assert GO.is_orchestrating("o1", store) and not GO.is_orchestrating("p1", store)
    assert not GO.is_orchestrating("s1", store) and not GO.is_orchestrating("", store)
    assert GO.is_orchestrating("o1") is False                    # no records file: the ordinary budget holds
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    assert GO.honoured(hooks) is False
    (hooks / "context_watch.py").write_text("KEY = '" + GO.ORCH_KEY + "'", encoding="utf-8")
    assert GO.honoured(hooks) is True


def test_the_orchestrator_budget_counts_only_once_context_watch_reads_it(world, monkeypatch):
    store, entries = healthy_fleet(world)
    (Path(store["o1"]["project"]) / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {HL.ORCH_KEY: "400000"}}), encoding="utf-8")
    monkeypatch.setattr(HL, "orchestrator_budget_in_force", lambda: False)
    lim = evaluate(world, store, entries)["projects"]["hub-repo"]["limits"]
    assert lim["orchestrator_budget"] == lim["budget"] and "does not read it" in lim["orchestrator_source"]
    monkeypatch.setattr(HL, "orchestrator_budget_in_force", lambda: True)
    lim = evaluate(world, store, entries)["projects"]["hub-repo"]["limits"]
    assert lim["orchestrator_budget"] == 400_000 and lim["orchestrator_source"] == "settings.local.json"


# ---- the app's JSON and the owner's decline -------------------------------------------------------------------
def test_the_api_carries_limits_recommendations_and_the_answer_address(world):
    store, entries = healthy_fleet(world)
    app = Path(store["p1"]["project"])
    (app / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "150000"}, "autoCompactWindow": 170_000}), encoding="utf-8")
    state = evaluate(world, store, entries)
    api = HL.api(state, now=NOW, ceiling_of=lambda folder: 80.0 if folder.endswith("app-repo") else None)
    assert api["ok"] is False and api["orchestrator"] == {"session": "o1", "name": "hub v1"}
    assert api["limits"]["app-repo"]["compaction_window_tokens"] == 170_000
    assert api["limits"]["app-repo"]["plan_usage_ceiling_pct"] == 80.0
    assert api["limits"]["hub-repo"]["plan_usage_ceiling_pct"] is None
    (rec,) = api["recommendations"]
    assert rec["from"] == 170_000 and rec["to"] == 200_000 and rec["answer"]["session"] == "o1"
    assert rec["answer"]["item"] == "health:window-close|app-repo|primary"
    assert {f["severity"] for f in api["findings"]} == {"warn"}
    (app / ".claude" / "settings.local.json").unlink()
    clean = HL.api(evaluate(world, store, entries), now=NOW, ceiling_of=lambda f: None)
    assert clean["ok"] is True and clean["recommendations"] == []


def test_a_declined_recommendation_stays_listed_and_wakes_nobody(world):
    store, entries = healthy_fleet(world)
    app = Path(store["p1"]["project"])
    (app / ".claude" / "settings.local.json").write_text(json.dumps(
        {"env": {"GNOMONKIT_CONTEXT_BUDGET": "150000"}, "autoCompactWindow": 170_000}), encoding="utf-8")
    state = evaluate(world, store, entries)
    assert HL.poll_findings(state)
    assert HL.decline("window-close|app-repo|primary", by="hub v1", now=NOW)["ok"]
    again = evaluate(world, store, entries)
    (f,) = kinds(again, "window-close")
    assert f["declined"] is True and HL.poll_findings(again) == []
    assert HL.api(again, ceiling_of=lambda x: None)["recommendations"][0]["declined"] is True
    assert HL.changes() == []                                    # a decline is not a limit change
    assert HL.decline("poller-stopped")["ok"] is False
