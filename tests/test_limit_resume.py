"""session-dispatch limit-resume: resuming the sessions the plan's usage limit stopped, once the window reset.

Synthetic data only: made-up projects under a temp root, a fake `claude` (from test_session_dispatch) that
records its calls, and transcripts written here in the shape Claude Code leaves when the limit stops a turn.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import limitresume as LR  # noqa: E402
from interjector import revive as RV  # noqa: E402
from interjector import roles as R  # noqa: E402
from test_session_dispatch import env, recorded, spawned  # noqa: E402,F401  (env is a fixture)

H = 3600.0
NOW = 1_790_000_000.0


# ---- transcripts ----------------------------------------------------------------------------------------
def reply(text, at, **extra):
    return dict({"type": "assistant", "timestamp": RV.iso(at), "isSidechain": False,
                 "message": {"role": "assistant", "id": "m%d" % int(at), "content": [{"type": "text", "text": text}]}},
                **extra)


def limit_msg(at, resets=None, kind="five_hour"):
    info = {"status": "rejected", "rateLimitType": kind}
    if resets is not None:
        info["resetsAt"] = int(resets)
    return reply("You've hit your limit (synthetic)", at, apiError=LR.LIMIT_ERROR,
                 apiErrorParams={"rate_limit_info": info})


def tool_result(at):
    return {"type": "user", "timestamp": RV.iso(at),
            "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}}


def test_limit_stop_reads_the_last_assistant_entry_and_the_reply_before_it():
    recs = [reply("Working on the parser now.", NOW - 100), tool_result(NOW - 90),
            limit_msg(NOW - 60, NOW + H), {"type": "system", "subtype": "turn_duration"}]
    stop = LR.limit_stop(recs)
    assert stop["at"] == NOW - 60 and stop["resets"] == NOW + H and stop["kind"] == "five_hour"
    assert stop["reply"] == "Working on the parser now."
    # A side chain's limit message is not the session's; a later real reply means it carried on.
    assert LR.limit_stop(recs[:2] + [dict(limit_msg(NOW - 60), isSidechain=True)]) is None
    assert LR.limit_stop(recs + [reply("Back at it.", NOW + 2 * H)]) is None
    assert LR.limit_stop([]) is None and LR.limit_stop([reply("done", NOW)]) is None
    # No reset time in the message: the window's own length after the stop is the latest it can reset.
    assert LR.reset_time(LR.limit_stop([limit_msg(NOW, kind="seven_day")])) == NOW + 7 * 86400
    assert LR.reset_time({"at": NOW, "resets": None, "kind": None}) == NOW + 5 * H


def test_is_paused_matches_a_folder_name_its_worktrees_and_an_absolute_folder(tmp_path):
    proj = tmp_path / "projects" / "demo-paused"
    paused = LR.paused_list("demo-paused, other ")
    assert paused == ["demo-paused", "other"] and LR.paused_list(["a", " ", "b"]) == ["a", "b"]
    assert LR.is_paused(str(proj), paused) == "demo-paused"
    assert LR.is_paused(str(tmp_path / "projects" / "demo-paused.worktrees" / "task"), paused) == "demo-paused"
    assert LR.is_paused(str(tmp_path / "projects" / "demo-paused-two"), paused) is None
    assert LR.is_paused(str(proj / "sub"), [str(tmp_path / "projects")]) == str(tmp_path / "projects")
    assert LR.is_paused(None, paused) is None and LR.is_paused(str(proj), []) is None


# ---- which sessions, and when ------------------------------------------------------------------------------
def entry(i, status="idle", alive=True, kind="background", state="blocked"):
    e = {"id": "lr%02d" % i, "sessionId": "3333-%d" % i, "name": "proj%d:job" % i, "kind": kind,
         "cwd": "/somewhere/p%d" % i, "state": state, "startedAt": int((NOW - 10 * H) * 1000)}
    if alive:
        e.update(pid=700 + i, status=status)
    return e


def rec(e, **fields):
    return dict({"role": "sub", "project": e["cwd"], "name": e["name"], "bg": True, "client": "background",
                 "sessionId": e["sessionId"]}, **fields)


def pick(store, entries, transcripts, paused=(), shares=None):
    rows = LR.select(store, entries, RV.why_not_live, R.entry_for, lambda e: transcripts.get(e["id"]),
                     lambda text: "a question" if text.rstrip().endswith("which one do you want?") else None,
                     list(paused), (lambda f: (shares or {}).get(f, 0.0)) if shares is not None else None)
    return rows


def write(tmp_path, name, recs):
    p = tmp_path / (name + ".jsonl")
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    return p


def test_select_takes_only_live_idle_dispatched_sessions_the_limit_stopped(tmp_path):
    es = [entry(i) for i in range(1, 10)]
    es[1] = entry(2, status="busy")
    es[2] = entry(3, alive=False)
    store = {e["id"]: rec(e) for e in es}
    store["lr04"]["done"] = True
    store["lr09"]["limit_resumed_for"] = RV.iso(NOW - H)
    lim = [reply("Carrying on with the tests.", NOW - H - 60), limit_msg(NOW - H, NOW)]
    ts = {e["id"]: write(tmp_path, e["id"], lim) for e in es}
    ts["lr05"] = write(tmp_path, "lr05", [reply("Waiting on a tool.", NOW - 60)])          # not the limit
    ts["lr06"] = write(tmp_path, "lr06", [reply("Two designs: which one do you want?", NOW - H - 60),
                                          limit_msg(NOW - H, NOW)])                       # waits on the owner
    es[6]["cwd"] = store["lr07"]["project"] = "/somewhere/paused-demo"
    rows = {r["id"]: r for r in pick(store, es, ts, paused=["paused-demo"])}
    assert {k for k, r in rows.items() if r["action"] == "candidate"} == {"lr01", "lr08"}
    why = {k: r.get("reason") for k, r in rows.items()}
    assert why["lr02"] == "busy" and "not running" in why["lr03"] and why["lr04"] == "it reported done"
    assert why["lr05"] == "not stopped by the usage limit" and "waiting on the owner" in why["lr06"]
    assert "paused" in why["lr07"] and "already resumed once" in why["lr09"]


def test_order_is_primaries_then_share_then_the_longest_stopped():
    def cand(i, role, share, at):
        return {"key": "k%d" % i, "id": "k%d" % i, "role": role, "share": share, "action": "candidate",
                "stop": {"at": at, "resets": NOW - H, "kind": "five_hour"}}
    rows = sorted([cand(1, "sub", 50, NOW - 3 * H), cand(2, "primary", 10, NOW - H), cand(3, "sub", 50, NOW - 4 * H),
                   cand(4, "sub", 80, NOW - H), cand(5, "primary", 30, NOW - H),
                   {"key": "k6", "id": "k6", "role": "primary", "action": "skip"}], key=LR.order_key)
    assert [r["id"] for r in rows] == ["k5", "k2", "k4", "k3", "k1", "k6"]


def test_select_weights_by_the_project_share(tmp_path):
    a, b = entry(1), entry(2)
    store = {"lr01": rec(a), "lr02": rec(b)}
    lim = [limit_msg(NOW - H, NOW)]
    ts = {"lr01": write(tmp_path, "a", lim), "lr02": write(tmp_path, "b", lim)}
    rows = pick(store, [a, b], ts, shares={b["cwd"]: 40.0})
    assert [r["id"] for r in rows] == ["lr02", "lr01"] and rows[0]["share"] == 40.0


def test_decide_waits_for_the_reset_the_meter_and_the_stagger_and_resumes_one():
    def rows():
        return [{"key": k, "id": k, "role": "sub", "action": "candidate",
                 "stop": {"at": NOW - 4 * H, "resets": resets, "kind": "five_hour"}}
                for k, resets in (("a", NOW - 120), ("b", NOW - 120), ("c", NOW + H))]
    out = LR.decide(rows(), NOW, {}, 80, 600, None)
    assert [r["action"] for r in out] == ["resume", "wait", "wait"]
    assert "one resume per pass" in out[1]["reason"] and "resets" in out[2]["reason"]
    hot = {"seven_day": {"pct": 91.0, "resets": NOW + 86400}}
    out = LR.decide(rows(), NOW, hot, 80, 600, None)
    assert out[0]["action"] == "wait" and "91%" in out[0]["reason"] and "ceiling 80" in out[0]["reason"]
    assert LR.decide(rows(), NOW, {"seven_day": {"pct": 60.0, "resets": NOW + 86400}}, 80, 600, None)[0]["action"] \
        == "resume"
    out = LR.decide(rows(), NOW, {}, 80, 600, NOW - 300)
    assert out[0]["action"] == "wait" and "5 min ago" in out[0]["reason"]
    assert LR.decide(rows(), NOW, {}, 80, 600, NOW - 601)[0]["action"] == "resume"
    # Within the grace minute after the reset it still waits: the window's clock and ours may differ.
    out = LR.decide(rows(), NOW - 100, {}, 80, 0, None)
    assert out[0]["action"] == "wait"


def test_brief_and_summary():
    text = LR.brief({"at": NOW, "kind": "five_hour"})
    assert "5-hour usage limit" in text and "Carry on" in text and "gone" in text
    assert LR.summary([]) == "nothing stopped by the usage limit"
    s = LR.summary([{"id": "a", "name": "p:a", "action": "resumed"}, {"id": "b", "action": "wait", "reason": "x"}])
    assert s.startswith("resumed p:a (a)") and "1 waiting (x)" in s


def test_settings_have_safe_defaults_and_reject_bad_values(monkeypatch, tmp_path):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_DISPATCH_"):
            monkeypatch.delenv(k)
    monkeypatch.setattr(R, "_profile_table", lambda: {})
    assert R.setting("limit_resume") is True and R.setting("limit_resume_stagger_minutes") == 10
    assert R.setting("limit_resume_ceiling_pct") == 80 and R.setting("limit_resume_every_minutes") == 5
    assert R.setting("paused_projects") == ""
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_RESUME", "off")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_RESUME_CEILING_PCT", "150")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_RESUME_EVERY_MINUTES", "0")
    assert R.setting("limit_resume") is False and R.setting("limit_resume_ceiling_pct") == 80
    assert R.setting("limit_resume_every_minutes") == 5
    monkeypatch.setattr(R, "_profile_table", lambda: {"paused_projects": ["demo-a", "demo-b"]})
    assert LR.paused_list(R.setting("paused_projects")) == ["demo-a", "demo-b"]


# ---- the command, against the fake claude -------------------------------------------------------------------
PARENT = {"cwd": os.getcwd(), "kind": "interactive", "sessionId": "9999-0", "name": "here:main", "state": "idle"}


def stuck(env, i, folder="alpha-shop", status="idle"):
    return {"cwd": str(env["projects"] / folder), "kind": "background", "id": "lr%02d" % i, "pid": 800 + i,
            "status": status, "sessionId": "4444-%d" % i, "name": "%s:job%d" % (folder, i), "state": "blocked",
            "startedAt": int((time.time() - 8 * H) * 1000)}


def transcript(env, e, recs):
    slug = "".join(ch if ch.isalnum() else "-" for ch in e["cwd"])
    d = Path(env["env"]["CLAUDE_CONFIG_DIR"]) / "projects" / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / (e["sessionId"] + ".jsonl")).write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")


def setup(env, *sessions, transcripts=None, **fields):
    env["agents"](list(sessions) + [PARENT])
    for e in sessions:
        recorded(env, e, **dict({"parent_id": PARENT["sessionId"]}, **fields.get(e["id"], {})))
        now = time.time()
        recs = (transcripts or {}).get(e["id"]) or [reply("Writing the migration.", now - 3 * H - 60),
                                                     limit_msg(now - 3 * H, now - 300)]
        transcript(env, e, recs)


def stops(env):
    return [c["args"][1] for c in env["calls"]() if c["args"][:1] == ["stop"]]


def resumed_ids(env):
    return [c["args"][c["args"].index("--resume") + 1] for c in spawned(env) if "--resume" in c["args"]]


def test_limit_resume_stops_and_resumes_the_primary_first_then_waits_for_the_stagger(env):
    sub, prim = stuck(env, 1), stuck(env, 2, "beta-site")
    setup(env, sub, prim, **{"lr02": {"role": "primary"}})
    rc, out, err = env["run"]("limit-resume")
    assert rc == 0, err
    assert stops(env) == ["lr02"] and resumed_ids(env) == ["4444-2"]
    [call] = [c for c in spawned(env) if "--resume" in c["args"]]
    assert Path(call["cwd"]).resolve() == (env["projects"] / "beta-site").resolve()
    assert "--model" not in call["args"] and "--effort" not in call["args"]     # its own model and effort
    [prompt] = [a for a in call["args"] if " is in " in a]
    brief = Path(prompt.split(" is in ", 1)[1].split(". Read", 1)[0])
    assert "Resumed after the usage limit reset" in brief.read_text(encoding="utf-8")
    assert "resumed beta-site:job2" in out and "1 waiting" in out
    store = json.loads((env["home"] / "dispatch" / "roles.json").read_text(encoding="utf-8"))
    rec2 = next(r for r in store.values() if r.get("resumed_from") == "4444-2" or r.get("sessionId") == "4444-2")
    assert rec2.get("limit_resumed_for")
    audit = (env["home"] / "dispatch" / "audit.jsonl").read_text(encoding="utf-8")
    assert '"event": "limit-resume"' in audit
    # The next pass, inside the stagger, resumes nothing more.
    rc, out, err = env["run"]("limit-resume", env_extra={"GNOMONKIT_DISPATCH_LIMIT_RESUME_STAGGER_MINUTES": "30"})
    assert rc == 0 and stops(env) == ["lr02"], err
    rc, out, _ = env["run"]("limit-resume", "--status")
    assert "resumed beta-site:job2" in out


def test_an_idle_machine_reads_nothing_and_the_off_switch_starts_nothing(env):
    rc, out, err = env["run"]("limit-resume")                      # no records: not even the session list
    assert rc == 0 and env["calls"]() == [] and "nothing stopped" in out, err
    setup(env, stuck(env, 1))
    rc, out, _ = env["run"]("limit-resume", env_extra={"GNOMONKIT_DISPATCH_LIMIT_RESUME": "false"})
    assert "off" in out and env["calls"]() == []
    rc, out, _ = env["run"]("limit-resume", "--scheduled", env_extra={
        "GNOMONKIT_DISPATCH_LIMIT_RESUME_EVERY_MINUTES": "5", "GNOMONKIT_DISPATCH_PAUSED_PROJECTS": "alpha-shop"})
    assert rc == 0 and out == "" and stops(env) == []                # the timer is silent when nothing happened


def test_an_idle_pass_stamps_when_it_ran_so_the_health_check_sees_the_timer(env):
    before = time.time()
    rc, _, err = env["run"]("limit-resume", "--scheduled")          # nothing stopped: no resume, no output
    assert rc == 0, err
    path = env["home"] / "dispatch" / "limit-resume.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(state["checked"], float) and state["checked"] >= before - 1
    assert "ran" not in state                                      # `ran` stays the last resume only
    rc, _, _ = env["run"]("limit-resume", "--dry-run")
    assert json.loads(path.read_text(encoding="utf-8"))["checked"] == state["checked"]   # a dry run is no pass


def test_health_reads_the_stamp_of_an_idle_pass_and_an_iso_ran(tmp_path, monkeypatch):
    from interjector import health as H
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    LR.launcher_path(LR.TIMER).parent.mkdir(parents=True, exist_ok=True)
    LR.launcher_path(LR.TIMER).write_text("x", encoding="utf-8")
    now = time.time()
    LR.save_state({"checked": now - 30, "ran": LR.iso(now - 86400)})
    mine = [t for t in H.installed_timers() if t[0] == LR.TIMER["command"]]
    assert len(mine) == 1 and abs(mine[0][2] - (now - 30)) < 2           # the idle stamp wins over the old resume
    LR.save_state({"ran": LR.iso(now - 600)})                            # an old-style state: the ISO time counts
    mine = [t for t in H.installed_timers() if t[0] == LR.TIMER["command"]]
    assert abs(mine[0][2] - (now - 600)) < 2


def test_a_hot_meter_a_window_not_reset_and_a_dry_run_start_nothing(env):
    now = time.time()
    a = stuck(env, 1)
    setup(env, a, transcripts={"lr01": [limit_msg(now - H, now + H)]})
    rc, out, _ = env["run"]("limit-resume", "--all")
    assert rc == 0 and stops(env) == [] and "window resets" in out
    b = stuck(env, 2, "beta-site")
    setup(env, b)
    (env["home"] / "plan-meter.json").write_text(json.dumps({"v": 1, "at": int(now * 1000), "limits": [
        {"kind": "seven_day", "percentUsed": 95, "resetsAt": RV.iso(now + 86400)}]}), encoding="utf-8")
    rc, out, _ = env["run"]("limit-resume", "--all")
    assert rc == 0 and stops(env) == [] and "95%" in out
    (env["home"] / "plan-meter.json").unlink()
    rc, out, _ = env["run"]("limit-resume", "--dry-run")
    assert rc == 0 and stops(env) == [] and resumed_ids(env) == [] and "would resume" in out


def test_install_dry_run_shows_the_repeating_task_and_registers_nothing(env):
    rc, out, err = env["run"]("limit-resume", "--install", "--dry-run")
    assert rc == 0, err
    assert "would register" in out and "every 5 min" in out
    assert not (env["home"] / "dispatch" / "limit_resume_timer.py").exists()
    compile(LR.launcher_text("C:/somewhere/dispatch.py", 5), "limit_resume_timer.py", "exec")
    ps = LR.install_script("C:/Py thon/pythonw.exe", Path("C:/gk/dispatch/limit_resume_timer.py"), 7,
                           RV.ps_quote, RV.win_arg)
    assert "-RepetitionInterval (New-TimeSpan -Minutes 7)" in ps and "RunLevel Limited" in ps and "IgnoreNew" in ps
    service, timer = LR.systemd_units("/usr/bin/python3", Path("/home/u/.gnomonkit/dispatch/t.py"), 5)
    assert "OnUnitActiveSec=5min" in timer and "Type=oneshot" in service
    assert b"StartInterval" in LR.launchd_plist("/usr/bin/python3", Path("/x/t.py"), 5)


# ---- the watch loop ---------------------------------------------------------------------------------------
def test_the_watch_loop_runs_limit_resume_with_stop_finished(monkeypatch):
    from interjector import watch as W
    seen = []

    class Fake:
        def revive_sessions(self, **kw):
            return {}

        def stop_finished(self):
            return []

        def limit_resume_sessions(self, **kw):
            seen.append(kw)
            return {}

    monkeypatch.setattr(W, "_dispatch", lambda: Fake())
    monkeypatch.setattr(W, "_active_sessions", lambda: [])
    monkeypatch.setattr(W, "prune", lambda *a: 0)
    monkeypatch.setattr(W, "refresh_leftovers", lambda: {})

    class Stop(Exception):
        pass

    def sleep(_):
        raise Stop

    monkeypatch.setattr(W.time, "sleep", sleep)
    with pytest.raises(Stop):
        W.run()
    assert seen == [{"hidden": True}]

    class Broken:
        def limit_resume_sessions(self, **kw):
            raise RuntimeError("boom")

    monkeypatch.setattr(W, "_dispatch", lambda: Broken())
    assert W.resume_after_limit() == {}
