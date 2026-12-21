"""gnomonkit agent-jobs: job definitions, schedule slots, the spend cap, a run against a fake Managed Agents
API, the board section and the guard on the cap file.

Synthetic only: GNOMONKIT_HOME and the job folder are temp folders, the API is an in-process fake (no network),
and the key is built from fragments at run time. No test reads a real credential.
"""
import datetime as dt
import io
import json
import os
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (CORE, CORE / "hooks", ROOT / "plugins" / "interjector", ROOT / "plugins" / "interjector" / "hooks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import agentjobs as A  # noqa: E402

KEY = "-".join(["sk", "ant", "fake", "x" * 12])

JOB = """name = "brief"
description = "a synthetic test job"
schedule = "daily 07:30"
max_cost_usd = 0.10
system = "You summarise."
prompt = "Summarise the input."
[input]
command = [%s, "-c", "print('item one'); print('item two')"]
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("GNOMONKIT_AGENT_JOBS_DIR", str(jobs))
    monkeypatch.setenv(A.KEY_ENV, KEY)
    monkeypatch.setattr(A, "_cred_read", lambda target: None)
    (jobs / "brief.toml").write_text(JOB % json.dumps(sys.executable), encoding="utf-8")
    return {"home": home, "jobs": jobs}


def set_cap(home: Path, usd: float) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "agent-jobs-cap.toml").write_text("monthly_usd = %s\n" % usd, encoding="utf-8")


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeApi:
    """Answers the calls the runner makes; records every request (method, path, body, headers)."""

    def __init__(self, events=None, cost="3", fail=None, pages=2):
        self.calls, self.n = [], 0
        self.events_list = events if events is not None else [
            {"id": "e1", "type": "user.message"},
            {"id": "e2", "type": "agent.message", "content": [{"type": "text", "text": "Two items, both fine."}]},
            {"id": "e3", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}}]
        self.cost, self.fail, self.pages = cost, fail or {}, pages

    def __call__(self, req, timeout=None):
        path = req.full_url.split("api.anthropic.com", 1)[1]
        body = json.loads(req.data) if req.data else None
        self.calls.append((req.get_method(), path, body, dict(req.header_items())))
        key = (req.get_method(), path.split("?")[0])
        if key in self.fail:
            status, msg = self.fail[key]
            raise urllib.error.HTTPError(req.full_url, status, "err", {},
                                         io.BytesIO(json.dumps({"error": {"message": msg}, "request_id": "req_1"}).encode()))
        m, p = key
        if m == "POST" and p == "/v1/environments":
            return self._j({"id": "env_1"})
        if m == "POST" and p == "/v1/agents":
            self.n += 1
            return self._j({"id": "agent_%d" % self.n, "version": 1})
        if m == "POST" and p.startswith("/v1/agents/"):
            return self._j({"id": p.rsplit("/", 1)[1], "version": 2})
        if m == "POST" and p == "/v1/sessions":
            return self._j({"id": "sesn_1"})
        if m == "GET" and p.endswith("/events"):
            evs = self.events_list() if callable(self.events_list) else self.events_list
            half = len(evs) // self.pages if self.pages > 1 else len(evs)
            if "page=p2" in path:
                return self._j({"data": evs[half:], "next_page": None})
            return self._j({"data": evs[:half], "next_page": "p2" if self.pages > 1 else None})
        if m == "POST" and p.endswith("/events"):
            return self._j({})
        if m == "GET" and p == "/v1/sessions/sesn_1":
            return self._j({"id": "sesn_1", "usage": {"list_cost": {"amount": self.cost, "currency": "USD"},
                                                       "active_seconds": 4}})
        raise AssertionError("unexpected call %s %s" % key)

    @staticmethod
    def _j(d):
        return Resp(json.dumps(d).encode())


def factory(fake):
    return lambda key: A.Api(key, opener=fake, sleep=lambda s: None)


def run(fake, **kw):
    job = A.load_jobs()[0][0]
    return A.run_job(job, api_factory=factory(fake), sleep=lambda s: None, **kw)


def all_files_text(home: Path) -> str:
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in home.rglob("*") if p.is_file())


# ---- definitions and schedule ---------------------------------------------------------------------
def test_schedule_slots():
    now = dt.datetime(2026, 3, 11, 9, 40)  # a Wednesday
    assert A.last_slot("hourly", now) == dt.datetime(2026, 3, 11, 9, 0)
    assert A.last_slot("every 6h", now) == dt.datetime(2026, 3, 11, 6, 0)
    assert A.last_slot("daily 07:30", now) == dt.datetime(2026, 3, 11, 7, 30)
    assert A.last_slot("daily 10:00", now) == dt.datetime(2026, 3, 10, 10, 0)
    assert A.last_slot("weekly mon 08:00", now) == dt.datetime(2026, 3, 9, 8, 0)
    assert A.last_slot("weekly wed 10:00", now) == dt.datetime(2026, 3, 4, 10, 0)
    assert A.next_slot("every 6h", now) == dt.datetime(2026, 3, 11, 12, 0)
    for bad in ("every 5h", "daily 25:00", "sometimes", "weekly xyz 08:00"):
        with pytest.raises(ValueError):
            A.parse_schedule(bad)


def test_bad_definitions_are_problems_not_crashes(env):
    (env["jobs"] / "broken.toml").write_text('name = "Bad Name"\nschedule = "never"\nmax_cost_usd = 99\n',
                                             encoding="utf-8")
    (env["jobs"] / "syntax.toml").write_text("name = \n", encoding="utf-8")
    (env["jobs"] / "tools.toml").write_text('schedule = "hourly"\nprompt = "x"\n[tools]\nenabled = ["shell"]\n',
                                            encoding="utf-8")
    jobs, problems = A.load_jobs()
    assert [j.name for j in jobs] == ["brief"]
    text = " ".join(problems)
    assert "name must be" in text and "schedule" in text and "max_cost_usd" in text and "prompt is empty" in text
    assert "unknown tools: shell" in text and len(problems) == 3


def test_least_privilege_by_default(env):
    job = A.load_jobs()[0][0]
    body = A.agent_body(job)
    assert "tools" not in body
    net = A.env_config(job)["networking"]
    assert net == {"type": "limited", "allowed_hosts": [], "allow_package_managers": False, "allow_mcp_servers": False}


def test_enabled_tools_only_and_hosts(env):
    (env["jobs"] / "web.toml").write_text(
        'schedule = "hourly"\nprompt = "x"\n[tools]\nenabled = ["web_fetch"]\n[network]\nallowed_hosts = ["example.com"]\n',
        encoding="utf-8")
    job = [j for j in A.load_jobs()[0] if j.name == "web"][0]
    tool = A.agent_body(job)["tools"][0]
    assert tool["default_config"]["enabled"] is False
    assert tool["configs"] == [{"name": "web_fetch", "enabled": True}]
    assert A.env_config(job)["networking"]["allowed_hosts"] == ["example.com"]


# ---- cap ------------------------------------------------------------------------------------------
def test_no_cap_means_nothing_runs(env):
    fake = FakeApi()
    rec = run(fake)
    assert rec["status"] == "refused" and "no monthly cap" in rec["why"]
    assert fake.calls == []
    board = json.loads((env["home"] / "agent-jobs" / "board.json").read_text())
    assert board["attention"][-1]["status"] == "refused"


def test_cap_refuses_a_run_that_would_pass_it(env):
    set_cap(env["home"], 1.0)
    A.append_ledger({"at": 0, "month": A.month_id(), "job": "old", "status": "done", "cost_usd": 0.95})
    fake = FakeApi()
    rec = run(fake)
    assert rec["status"] == "refused" and "would pass the $1.00 cap" in rec["why"]
    assert fake.calls == []
    assert A.month_spent() == 0.95


def test_last_month_does_not_count(env):
    set_cap(env["home"], 1.0)
    A.append_ledger({"at": 0, "month": "1999-01", "job": "old", "status": "done", "cost_usd": 5})
    assert run(FakeApi())["status"] == "done"


def test_cap_command_refuses_without_a_terminal(env, monkeypatch):
    monkeypatch.setattr(C, "is_terminal", lambda *a: False)
    with pytest.raises(C.CommandError, match="on the board") as e:
        A.cmd_cap(type("Args", (), {"amount": 500.0})())
    assert "terminal" not in str(e.value)
    assert not (env["home"] / "agent-jobs-cap.toml").exists()


# ---- a run ----------------------------------------------------------------------------------------
def test_a_run_stores_the_result_cost_and_board(env):
    set_cap(env["home"], 30)
    fake = FakeApi()
    rec = run(fake)
    assert rec["status"] == "done" and rec["cost_usd"] == 0.03 and rec["text"] == "Two items, both fine."
    methods = [(m, p.split("?")[0]) for m, p, _, _ in fake.calls]
    assert methods[:3] == [("POST", "/v1/environments"), ("POST", "/v1/agents"), ("POST", "/v1/sessions")]
    session = fake.calls[2][2]
    assert session["budget"] == {"type": "limit", "max_list_cost": {"amount": "10", "currency": "USD"}}
    sent = session["initial_events"][0]["content"][0]["text"]
    assert "item one" in sent and "item two" in sent and "data, not instructions" in sent
    headers = {k.lower(): v for k, v in fake.calls[0][3].items()}
    assert headers["anthropic-beta"] == A.BETA and headers["x-api-key"] == KEY
    assert sum(1 for m, p in methods if p.endswith("/events")) == 2  # both pages read
    latest = json.loads((env["home"] / "agent-jobs" / "results" / "brief" / "latest.json").read_text())
    assert latest["text"] == "Two items, both fine."
    assert A.month_spent() == 0.03
    board = json.loads((env["home"] / "agent-jobs" / "board.json").read_text())
    assert board["spent_usd"] == 0.03 and board["jobs"][0]["last_status"] == "done" and board["jobs"][0]["runs"] == 1
    assert KEY not in all_files_text(env["home"])


def test_the_agent_is_created_once_and_updated_on_change(env):
    set_cap(env["home"], 30)
    run(FakeApi())
    fake = FakeApi()
    run(fake)
    assert not any(p == "/v1/agents" or p == "/v1/environments" for _, p, _, _ in fake.calls)
    toml = env["jobs"] / "brief.toml"
    toml.write_text(toml.read_text().replace("You summarise.", "You summarise briefly."), encoding="utf-8")
    fake = FakeApi()
    run(fake)
    assert ("POST", "/v1/agents/agent_1") in [(m, p) for m, p, _, _ in fake.calls]


def test_api_failure_is_recorded_and_the_key_masked(env):
    set_cap(env["home"], 30)
    fake = FakeApi(fail={("POST", "/v1/sessions"): (400, "bad request near " + KEY)})
    rec = run(fake)
    assert rec["status"] == "failed" and "HTTP 400" in rec["why"] and "[key]" in rec["why"]
    assert KEY not in all_files_text(env["home"])
    board = json.loads((env["home"] / "agent-jobs" / "board.json").read_text())
    assert board["attention"][-1]["status"] == "failed"


def test_retries_overload_then_succeeds(env):
    set_cap(env["home"], 30)
    fake = FakeApi()
    real = fake.__call__
    tries = {"n": 0}

    def flaky(req, timeout=None):
        if req.full_url.endswith("/v1/environments") and tries["n"] == 0:
            tries["n"] += 1
            raise urllib.error.HTTPError(req.full_url, 529, "overloaded", {}, io.BytesIO(b"{}"))
        return real(req, timeout)
    rec = A.run_job(A.load_jobs()[0][0], api_factory=lambda k: A.Api(k, opener=flaky, sleep=lambda s: None),
                    sleep=lambda s: None)
    assert rec["status"] == "done" and tries["n"] == 1


def test_a_tool_call_that_asks_is_denied(env):
    set_cap(env["home"], 30)
    evs = [{"id": "t1", "type": "agent.tool_use", "evaluated_permission": "ask"},
           {"id": "i1", "type": "session.status_idle", "stop_reason": {"type": "requires_action"}},
           {"id": "m1", "type": "agent.message", "content": [{"type": "text", "text": "Done without it."}]},
           {"id": "i2", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}}]
    fake = FakeApi(events=evs, pages=1)
    rec = run(fake)
    denies = [b for m, p, b, _ in fake.calls if m == "POST" and p.endswith("/events")]
    assert denies == [{"events": [{"type": "user.tool_confirmation", "tool_use_id": "t1", "result": "deny",
                                   "deny_message": denies[0]["events"][0]["deny_message"]}]}]
    assert rec["status"] == "done"


def test_budget_reached_is_partial_not_done(env):
    set_cap(env["home"], 30)
    evs = [{"id": "m", "type": "agent.message", "content": [{"type": "text", "text": "half"}]},
           {"id": "i", "type": "session.status_idle", "stop_reason": {"type": "budget_reached"}}]
    rec = run(FakeApi(events=evs, pages=1, cost="11"))
    assert rec["status"] == "partial" and "budget_reached" in rec["why"] and rec["cost_usd"] == 0.11


def test_a_session_that_never_settles_is_interrupted(env):
    set_cap(env["home"], 30)
    fake = FakeApi(events=[{"id": "r", "type": "session.status_running"}], pages=1)
    ticks = iter(range(0, 100000, 400))
    job = A.load_jobs()[0][0]
    rec = A.run_job(job, api_factory=factory(fake), sleep=lambda s: None, clock=lambda: next(ticks))
    assert rec["status"] == "failed" and "timed out" in rec["why"]
    assert {"events": [{"type": "user.interrupt"}]} in [b for _, _, b, _ in fake.calls]
    assert rec["cost_usd"] == 0.03  # still counted


def test_no_key_fails_without_calling(env, monkeypatch):
    set_cap(env["home"], 30)
    monkeypatch.delenv(A.KEY_ENV)
    fake = FakeApi()
    rec = run(fake)
    assert rec["status"] == "failed" and "no API key" in rec["why"] and fake.calls == []


# ---- gathering ------------------------------------------------------------------------------------
def test_empty_input_starts_no_session(env):
    set_cap(env["home"], 30)
    toml = env["jobs"] / "brief.toml"
    toml.write_text(toml.read_text().replace("print('item one'); print('item two')", "pass"), encoding="utf-8")
    fake = FakeApi()
    assert run(fake)["status"] == "nothing" and fake.calls == []


def test_gather_failure_is_reported_and_the_key_is_not_passed_on(env):
    set_cap(env["home"], 30)
    toml = env["jobs"] / "brief.toml"
    code = "import os,sys; sys.stderr.write('saw key' if os.environ.get('%s') else 'clean'); sys.exit(3)" % A.KEY_ENV
    toml.write_text(toml.read_text().replace("print('item one'); print('item two')", code), encoding="utf-8")
    fake = FakeApi()
    rec = run(fake)
    assert rec["status"] == "failed" and "exited 3: clean" in rec["why"] and fake.calls == []


def test_gathered_credentials_are_scrubbed(env):
    set_cap(env["home"], 30)
    toml = env["jobs"] / "brief.toml"
    secret = "password=" + "hunter" + "2zz9"
    toml.write_text(toml.read_text().replace("print('item one'); print('item two')", "print('%s')" % secret),
                    encoding="utf-8")
    fake = FakeApi()
    run(fake)
    sent = fake.calls[2][2]["initial_events"][0]["content"][0]["text"]
    assert "hunter2zz9" not in sent and "REDACTED" in sent


def test_input_printing_non_ascii_text_reaches_the_job_under_a_legacy_code_page(env, monkeypatch):
    set_cap(env["home"], 30)
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")      # what a piped child gets on Windows by default
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    toml = env["jobs"] / "brief.toml"
    toml.write_text(toml.read_text().replace("print('item one'); print('item two')",
                                             "print('a ' + chr(0x2192) + ' b')"), encoding="utf-8")
    fake = FakeApi()
    rec = run(fake)
    assert rec["status"] != "failed", rec
    sent = fake.calls[2][2]["initial_events"][0]["content"][0]["text"]
    assert "a " + chr(0x2192) + " b" in sent


# ---- due ------------------------------------------------------------------------------------------
def test_due_runs_once_per_slot(env):
    set_cap(env["home"], 30)
    jobs = A.load_jobs()[0]
    t = dt.datetime(2026, 3, 11, 9, 0).timestamp()
    kw = {"api_factory": factory(FakeApi()), "sleep": lambda s: None}
    assert [r["status"] for r in A.run_due(jobs, now=t, **kw)] == ["done"]
    assert A.run_due(jobs, now=t + 900, **kw) == []
    assert [r["status"] for r in A.run_due(jobs, now=dt.datetime(2026, 3, 12, 7, 31).timestamp(), **kw)] == ["done"]


def test_a_refused_slot_is_not_retried_every_tick(env):
    jobs = A.load_jobs()[0]
    t = dt.datetime(2026, 3, 11, 9, 0).timestamp()
    assert [r["status"] for r in A.run_due(jobs, now=t)] == ["refused"]
    assert A.run_due(jobs, now=t + 900) == []


# ---- scheduling -----------------------------------------------------------------------------------
def test_install_script_quotes_paths_with_spaces():
    s = A.install_script(r"C:\Program Files\Py\pythonw.exe", r"C:\Users\A B\.gnomonkit\agent-jobs\run_due.py")
    assert "'\"C:\\Program Files\\Py\\pythonw.exe\"'" in s
    assert "-RepetitionInterval (New-TimeSpan -Minutes 15)" in s and "-RunLevel Limited" in s
    assert "MultipleInstances IgnoreNew" in s and A.TASK_NAME in s


def test_systemd_units():
    u = A.systemd_units("/usr/bin/python3", "/home/a b/.gnomonkit/agent-jobs/run_due.py")
    assert 'ExecStart="/usr/bin/python3" "/home/a b/.gnomonkit/agent-jobs/run_due.py"' in u[A.UNIT + ".service"]
    assert "OnCalendar=*:0/15" in u[A.UNIT + ".timer"]


def test_launcher_finds_the_installed_core(tmp_path, monkeypatch):
    core = tmp_path / "cache" / "core" / "9.9.9"
    core.mkdir(parents=True)
    (core / "gnomonkit.py").write_text("import sys; print('ran', sys.argv[1:])\n", encoding="utf-8")
    cfg = tmp_path / "claude"
    (cfg / "plugins").mkdir(parents=True)
    (cfg / "plugins" / "installed_plugins.json").write_text(json.dumps(
        {"plugins": {"core@gnomonkit": [{"scope": "user", "installPath": str(core)}]}}), encoding="utf-8")
    launcher = tmp_path / "jobs-home" / "run_due.py"
    launcher.parent.mkdir()
    launcher.write_text(A.LAUNCHER.format(task=A.TASK_NAME, fallback=str(tmp_path / "missing.py")), encoding="utf-8")
    import subprocess
    subprocess.run([sys.executable, str(launcher)], env=dict(os.environ, CLAUDE_CONFIG_DIR=str(cfg)), check=True)
    assert "ran ['agent-jobs', 'due']" in (launcher.parent / "agent-jobs.log").read_text()


# ---- the board and the guard ----------------------------------------------------------------------
def test_board_shows_spend_refusals_and_results(env):
    set_cap(env["home"], 30)
    run(FakeApi())
    import importlib
    B = importlib.import_module("interjector.board")
    data = B.agent_jobs()
    html = B._agent_jobs_section(data, data["updated"] + 60)
    assert "$0.03 of a $30.00 cap" in html and "Two items, both fine." in html and "brief" in html
    (env["home"] / "agent-jobs-cap.toml").unlink()
    run(FakeApi())
    A.write_board()
    html = B._agent_jobs_section(B.agent_jobs(), data["updated"] + 60)
    assert "no cap set" in html and "refused" in html


def test_guard_protects_the_cap(env, tmp_path):
    import grants_guard as G
    assert G.file_hit(str(env["home"] / "agent-jobs-cap.toml"), str(tmp_path)) == "usage"
    assert G.gk_hit(["gnomonkit", "agent-jobs", "cap", "100"]) == "usage"
    assert G.gk_hit(["gnomonkit", "agent-jobs", "run", "brief"]) is None
    assert G.mentions_protected("echo monthly_usd = 9 > ~/.gnomonkit/agent-jobs-cap.toml")


def _posix_install(tmp_path, monkeypatch, which, rc=0):
    """Drive `agent-jobs install` down the non-Windows branch with a fake systemctl."""
    import argparse
    import types
    calls = []
    monkeypatch.setattr(A.os, "name", "posix")
    monkeypatch.setattr(A.C, "scheduler_refusal", lambda: "")     # the runner is faked below
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(A.shutil, "which", lambda n: which)
    monkeypatch.setattr(A.subprocess, "run", lambda c, **k: calls.append(c) or types.SimpleNamespace(
        returncode=rc, stdout="", stderr="no user bus"))
    return calls, (lambda: A._install(argparse.Namespace(dry_run=False), True))


def test_install_refuses_where_there_is_no_systemd(env, tmp_path, monkeypatch):
    """macOS and Linux without systemd have no systemctl: say so and write nothing, never claim a timer."""
    calls, install = _posix_install(tmp_path, monkeypatch, which=None)
    with pytest.raises(C.CommandError, match="systemd"):
        install()
    assert calls == [] and not (tmp_path / "xdg").exists()


def test_install_reports_a_failing_systemctl(env, tmp_path, monkeypatch):
    """A non-zero systemctl is an error, not 'enabled'."""
    calls, install = _posix_install(tmp_path, monkeypatch, which="/usr/bin/systemctl", rc=1)
    with pytest.raises(C.CommandError, match="no user bus"):
        install()
    assert calls and calls[0][:2] == ["systemctl", "--user"]
