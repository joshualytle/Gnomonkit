"""The sign-in watch (hooks/gk_loginwatch.py) and the recovery after a lapse (interjector/loginrecover.py): reading
the end date without leaking anything else, rating it, the lapse record, the poll's rows and its hold during a
lapse, waking the stopped sessions and verifying them, the owner item and alert, `gnomonkit login status`, and
the board and health views.

Synthetic data only: credentials files and `claude auth status` answers are built here at runtime from fragments
(no real token shape, account or organisation id), under pytest's tmp_path, with made-up session ids and names.
"""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
DISPATCH = IJ / "skills" / "session-dispatch" / "dispatch.py"
for p in (str(CORE), str(CORE / "hooks"), str(IJ)):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_loginwatch as LW  # noqa: E402
from interjector import loginrecover as LRC  # noqa: E402

SCRUB = ("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_", "ANTHROPIC_", "CLAUDE_CODE_")
DAY = 86400.0
NOW = 1_800_000_000.0
# Made-up secrets, built from pieces so no scanner reads them as real ones.
SECRET = "-".join(["fake", "access", "value", "x" * 6])
REFRESH = "-".join(["fake", "refresh", "value", "y" * 6])
ACCOUNT = "-".join(["acct", "0000", "aaaa"])
ORG = "-".join(["org", "1111", "bbbb"])
MAIL = "someone" + "@" + "example.invalid"
LEAKS = (SECRET, REFRESH, ACCOUNT, ORG, MAIL)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(SCRUB) or k in ("CLAUDE_CONFIG_DIR",):
            monkeypatch.delenv(k, raising=False)
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("GNOMONKIT_HOME", str(h / ".gnomonkit"))
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "off")
    cfg = tmp_path / "claude-config"
    cfg.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    return cfg


def creds(cfg: Path, expires_s=None, oauth=True, raw=None) -> Path:
    path = cfg / ".credentials.json"
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
        return path
    body = {"other": {"accountUuid": ACCOUNT}}
    if oauth:
        o = {"accessToken": SECRET, "refreshToken": REFRESH, "expiresAt": int((NOW + 3600) * 1000),
             "scopes": ["user:inference"], "subscriptionType": "demo", "organizationUuid": ORG, "accountUuid": ACCOUNT}
        if expires_s is not None:
            o["refreshTokenExpiresAt"] = int(expires_s * 1000)
        body["claudeAiOauth"] = o
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def no_leak(value) -> None:
    text = json.dumps(value, default=str) if not isinstance(value, str) else value
    for s in LEAKS:
        assert s not in text


def cli(json_body=None, line=None):
    """A fake `claude auth status` runner: --json answers `json_body` (plus account details that must be dropped),
    --text answers the account lines and `line`."""
    def run(argv):
        if argv[-1] == "--json":
            if json_body is None:
                return None
            return json.dumps({**json_body, "email": MAIL, "orgId": ORG, "storedLoginOrganizationUuid": ORG})
        if line is None:
            return None
        return "Login method: demo account\nOrganization: %s\nEmail: %s\n%s\n" % (ORG, MAIL, line)
    return run


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


# ---- reading the one number ------------------------------------------------------------------------------------
def test_the_file_reader_returns_the_expiry_and_nothing_else(home):
    path = creds(home, NOW + 20 * DAY)
    r = LW.read_expiry(str(path))
    assert r == {"applies": True, "expires_at": NOW + 20 * DAY, "why": ""}
    no_leak(r)


@pytest.mark.parametrize("raw,applies", [
    ('{"claudeAiOauth": {"accessToken": "%s", "refreshTokenExpiresAt": "soon"}}' % SECRET, None),
    ('{"claudeAiOauth": {"accessToken": "%s"' % SECRET, None),           # broken JSON with a secret in it
    ('{"other": {"accountUuid": "%s"}}' % ACCOUNT, False),
    ('[1, 2, "%s"]' % ORG, False),
])
def test_a_broken_or_foreign_file_never_fails_and_never_shows_its_content(home, raw, applies):
    r = LW.read_expiry(str(creds(home, raw=raw)))
    assert r["applies"] is applies and r["expires_at"] is None and r["why"]
    no_leak(r)


def test_no_file_and_other_sign_in_methods_are_not_applicable(home, monkeypatch):
    assert LW.read_expiry(str(home / "missing.json"))["applies"] is False
    creds(home, NOW + DAY)
    for var in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.setenv(var, "1")
        got = LW.read_login(env=dict(os.environ), runner=cli({"loggedIn": True}))
        assert got["applies"] is False and var in got["why"]
        assert LW.check(now=NOW, state={}, save=False, env=dict(os.environ))["state"] == LW.NA
        monkeypatch.delenv(var)


def test_an_oversized_file_is_not_read(home):
    path = creds(home, raw="x" * (LW.MAX_BYTES + 10))
    assert LW.read_expiry(str(path))["applies"] is None


def test_claude_code_is_asked_first_and_only_its_dates_are_kept(home):
    creds(home, NOW + 50 * DAY)                          # would say something else: it is not read
    later = NOW + 10 * DAY
    line = "Sign-in ends: between %s and %s (%s)" % (day(later - 3 * DAY), day(later), iso(later))
    got = LW.read_login(runner=cli({"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": iso(later)}, line))
    assert got["source"] == "claude auth status" and got["expires_at"] == pytest.approx(later)
    assert got["earliest"] <= later - 3 * DAY + 1 and got["earliest"] > later - 4 * DAY
    no_leak(got)
    r = LW.check(now=NOW, state={}, save=False, runner=cli({"loggedIn": True, "authMethod": "claude.ai",
                                                              "loginExpiresAt": iso(later)}, line))
    assert r["state"] == LW.WARN and "may end it any time" in r["text"]
    no_leak(r)


def test_claude_code_saying_signed_out_or_may_have_ended_is_a_lapse(home):
    assert LW.level(LW.read_login(runner=cli({"loggedIn": False})), NOW, 7, 2) == LW.EXPIRED
    got = LW.read_login(runner=cli(None, "Sign-in ends: may have ended (%s)" % iso(NOW + DAY)))
    assert LW.level(got, NOW, 7, 2) == LW.EXPIRED
    got = LW.read_login(runner=cli(None, "Sign-in ends: any day now (%s)" % iso(NOW + 2 * DAY)))
    assert LW.level(got, NOW, 7, 1) == LW.URGENT


def test_another_method_from_claude_code_is_not_applicable(home):
    got = LW.read_login(runner=cli({"loggedIn": True, "authMethod": "api_key"}))
    assert got["applies"] is False and "api_key" in got["why"]


def test_without_claude_code_the_file_is_the_fallback(home):
    creds(home, NOW + 30 * DAY)
    got = LW.read_login(runner=lambda argv: None)
    assert got["source"] == "credentials file" and got["expires_at"] == NOW + 30 * DAY


# ---- rating and settings ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("days,want", [(30, LW.OK), (6.5, LW.WARN), (1.5, LW.URGENT), (-0.1, LW.EXPIRED)])
def test_levels(days, want):
    assert LW.level({"applies": True, "expires_at": NOW + days * DAY}, NOW, 7, 2) == want


def test_settings_from_the_environment_and_bad_values_ignored():
    assert LW.settings(env={}, table={}) == {"on": True, "warn_days": 7, "urgent_days": 2}
    s = LW.settings(env={"GNOMONKIT_DISPATCH_LOGIN_WARN_DAYS": "10", "GNOMONKIT_DISPATCH_LOGIN_URGENT_DAYS": "x"},
                    table={"login_watch": False})
    assert s == {"on": False, "warn_days": 10, "urgent_days": 2}
    assert LW.settings(env={}, table={"login_warn_days": 1, "login_urgent_days": 3})["urgent_days"] == 1


def test_steps_are_numbered_and_name_login():
    s = LW.steps(lapsed=True, orchestrator="demo:main")
    assert [x.split(".")[0] for x in s] == ["1", "2", "3", "4"] and "/login" in s[0] and "demo:main" in s[3]


# ---- the lapse record and the poll rows --------------------------------------------------------------------------
def test_a_warning_repeats_daily_and_the_lapse_is_recorded_with_its_times(home):
    st = {}
    creds(home, NOW + 5 * DAY)
    r = LW.check(now=NOW, state=st, save=False, cli=False)
    rows = LW.poll_rows(r)
    assert r["state"] == LW.WARN and len(rows) == 1 and "1. " in rows[0][1]
    nxt = LW.poll_rows(LW.check(now=NOW + DAY, state=st, save=False, cli=False))
    assert nxt[0][0] != rows[0][0]                       # a new day: a new key, so it wakes again
    assert LW.check(now=NOW + 4 * DAY, state=st, save=False, cli=False)["state"] == LW.URGENT
    lapsed = LW.check(now=NOW + 6 * DAY, state=st, save=False, cli=False)
    assert lapsed["state"] == LW.EXPIRED and lapsed["lapse"]["start"] == NOW + 5 * DAY
    assert LW.poll_rows(lapsed) == [(LW.HELD_LAPSED, lapsed["text"])]
    creds(home, NOW + 40 * DAY)                          # the owner signed in again
    back = LW.check(now=NOW + 6 * DAY + 600, state=st, save=False, cli=False)
    assert back["lapse"] is None and back["ended_lapse"]["start"] == NOW + 5 * DAY
    lapse_rows = [k for k, _ in LW.poll_rows(back) if k.startswith(LW.KEY + "lapse|")]
    assert lapse_rows and "down" in LW.lapse_line(back["ended_lapse"])
    assert st["lapses"][-1]["start"] == NOW + 5 * DAY
    log = (Path(os.environ["GNOMONKIT_HOME"]) / "dispatch" / "login-watch.log").read_text(encoding="utf-8")
    assert "lapse started" in log and "lapse ended" in log
    no_leak(log)


def test_signed_out_sessions_date_a_lapse_but_never_open_one_while_the_login_is_valid(home):
    signed = [{"session": "s1", "name": "a", "at": NOW - 60}]
    st = {}
    creds(home, NOW + 20 * DAY)
    r = LW.check(now=NOW, state=st, save=False, cli=False, signed_out=signed)
    assert r["lapse"] is None and LW.poll_rows(r) == []      # an old signed-out session never holds the poll
    r = LW.check(now=NOW, state=st, save=False, runner=cli({"loggedIn": False}), signed_out=signed)
    assert r["state"] == LW.EXPIRED and r["lapse"]["start"] == NOW - 60 and "signed out" in r["lapse"]["cause"]
    back = cli({"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": iso(NOW + 30 * DAY)})
    assert LW.check(now=NOW + 300, state=st, save=False, runner=back)["ended_lapse"]["start"] == NOW - 60


def test_the_poll_holds_every_wake_while_the_login_is_lapsed():
    from interjector import poll as P
    rows = {"login": [(LW.HELD_LAPSED, "lapsed")], "trust": [("trustmon|x|d", "folder permissions: x")]}
    clock = [NOW]
    t = P.Tick(resume=lambda: {}, queue=lambda: {}, owner=lambda: [], clock=lambda: clock[0],
               trust=lambda: rows["trust"], login=lambda: rows["login"])
    state = {}
    assert t.poll(state) == [] and t.lapsed and "lapsed" in t.held_line()
    out = []
    assert P.run(t, every_s=1, heartbeat_s=0.0, once=True, out=out.append, load=lambda: state,
                 save=lambda s: None) == 0
    assert not any("heartbeat" in x for x in out)
    rows["login"] = [(LW.KEY + "lapse|1", "sign-in: the login lapsed ...")]
    clock[0] += 60
    woke = t.poll(state)
    assert "folder permissions: x" in woke and any("lapsed" in w for w in woke) and not t.lapsed


# ---- recovery ------------------------------------------------------------------------------------------------------
def transcript(path: Path, entries) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return path


def reply(t, text="working on it"):
    return {"type": "assistant", "timestamp": iso(t), "message": {"content": [{"type": "text", "text": text}]}}


def login_error(t):
    return {"type": "assistant", "timestamp": iso(t), "isApiErrorMessage": True, "error": "authentication_failed",
            "message": {"content": [{"type": "text", "text": "Login reached its time limit · Please run /login"}]}}


@pytest.fixture
def fleet(tmp_path):
    d = tmp_path / "t"
    d.mkdir()
    paths = {
        "s-primary": transcript(d / "p.jsonl", [reply(NOW - 900), login_error(NOW - 600)]),
        "s-sub": transcript(d / "s.jsonl", [reply(NOW - 900), login_error(NOW - 500)]),
        "s-paused": transcript(d / "q.jsonl", [login_error(NOW - 400)]),
        "s-skip": transcript(d / "k.jsonl", [login_error(NOW - 400)]),
        "s-fine": transcript(d / "f.jsonl", [reply(NOW - 100)]),
        "s-side": transcript(d / "x.jsonl", [reply(NOW - 900), {**login_error(NOW - 50), "isSidechain": True}]),
    }
    entries = [{"sessionId": k, "id": k[2:6], "name": n, "cwd": "/w/" + n, "status": "idle", "pid": 1}
               for k, n in (("s-primary", "demo:main"), ("s-sub", "sub:main/one"), ("s-paused", "paused-proj:main"),
                            ("s-skip", "skipme:main"), ("s-fine", "other:main"), ("s-side", "side:main"))]
    return entries, paths


def test_the_signal_is_the_last_main_chain_assistant_entry():
    assert LRC.signed_out([reply(NOW - 10), login_error(NOW)]) == {"at": NOW}
    assert LRC.signed_out([login_error(NOW - 10), reply(NOW)]) is None
    assert LRC.signed_out([reply(NOW - 10), {**login_error(NOW), "isSidechain": True}]) is None
    assert LRC.signed_out([{"type": "assistant", "timestamp": iso(NOW), "isApiErrorMessage": True,
                            "message": {"content": "Overloaded"}}]) is None


def test_recovery_wakes_each_once_and_counts_only_what_transcripts_show(fleet):
    entries, paths = fleet
    tf = lambda e: paths[e["sessionId"]]                                    # noqa: E731
    st = {}
    out = LRC.recovery(entries, tf, st, NOW, skip=["skipme"])
    assert sorted(r["session"] for r in out["targets"]) == ["s-paused", "s-primary", "s-sub"]   # paused included
    assert [r["session"] for r in out["skipped"]] == ["s-skip"] and "skip list" in out["skipped"][0]["why"]
    valid = {"state": LW.OK, "ran": NOW, "lapse": None}
    rows = LRC.poll_rows(out, valid)
    assert len(rows) == 1 and "3 sessions still signed out" in rows[0][1]
    assert LRC.poll_rows(out, {"state": LW.EXPIRED, "ran": NOW, "lapse": {"start": 1}}) == []   # nobody can act yet
    LRC.mark_sent(st, out["targets"], NOW + 60)
    assert LRC.mark_sent(st, out["targets"], NOW + 61) == []                 # no duplicate wake-ups
    # The primary answers; the sub stays silent; the paused one hits the error again; nothing claims "all awake".
    transcript(paths["s-primary"], [login_error(NOW - 600), reply(NOW + 120, "back")])
    transcript(paths["s-paused"], [login_error(NOW - 400), login_error(NOW + 90)])
    out2 = LRC.recovery(entries, tf, st, NOW + 60 + LRC.GRACE_S, skip=["skipme"])
    c = out2["counts"]
    assert (c["delivered"], c["verified_awake"], c["no_answer_yet"], c["still_signed_out"]) == (3, 1, 1, 1)
    keys = [k for k, _ in LRC.poll_rows(out2, valid)]
    assert any("|unverified|s-sub|" in k for k in keys) and any("|still|s-paused|" in k for k in keys)
    assert not any("|recovered|" in k for k in keys)
    # The sub answers; the paused session's list entry goes away: the recovery settles, with its counts.
    transcript(paths["s-sub"], [login_error(NOW - 500), reply(NOW + 2000)])
    out3 = LRC.recovery([e for e in entries if e["sessionId"] != "s-paused"], tf, st, NOW + 3000, skip=["skipme"])
    c = out3["counts"]
    assert (c["delivered"], c["verified_awake"], c["gone"], c["no_answer_yet"], c["still_signed_out"]) == (3, 2, 1, 0, 0)
    done = [line for k, line in LRC.poll_rows(out3, valid) if "|recovered|" in k]
    assert done and "3 messages delivered, 2 verified awake" in done[0]
    log = (Path(os.environ["GNOMONKIT_HOME"]) / "dispatch" / "login-watch.log").read_text(encoding="utf-8")
    assert log.count('"woken"') == 3 and log.count("verified awake") == 2 and "gone before it answered" in log


def test_a_paused_project_is_skipped_never_woken(fleet):
    """The paused-projects rule holds for the recovery list as for every other poll pass: a signed-out session
    of a paused project is listed as skipped with the reason and never becomes a target."""
    entries, paths = fleet
    entries = [{**e, "cwd": "/w/paused-proj"} if e["sessionId"] == "s-paused" else e for e in entries]
    tf = lambda e: paths[e["sessionId"]]                                    # noqa: E731
    out = LRC.recovery(entries, tf, {}, NOW, skip=["skipme"], paused=["paused-proj"])
    assert sorted(r["session"] for r in out["targets"]) == ["s-primary", "s-sub"]
    why = {r["session"]: r["why"] for r in out["skipped"]}
    assert set(why) == {"s-paused", "s-skip"}
    assert "paused" in why["s-paused"] and "paused-proj" in why["s-paused"]
    assert out["counts"]["skipped"] == 2
    rows = LRC.poll_rows(out, {"state": LW.OK, "ran": NOW, "lapse": None})
    assert len(rows) == 1 and "2 sessions still signed out" in rows[0][1] and "paused-proj" not in rows[0][1]


def test_a_transcript_time_with_an_explicit_utc_offset_is_read():
    assert LRC.epoch("2027-01-01T00:00:00Z") == LRC.epoch("2027-01-01T00:00:00+00:00") \
        == LRC.epoch("2027-01-01T00:00:00") is not None
    assert LRC.epoch("2027-01-01T00:00:00.5+00:00") == LRC.epoch("2027-01-01T00:00:00Z") + 0.5
    assert LRC.epoch("2027-01-01T00:00:00+02:00") is None          # another offset is not guessed at


def test_a_signed_out_answer_on_a_non_zero_exit_is_still_read(monkeypatch):
    import subprocess
    monkeypatch.setattr(LW.G, "claude_command", lambda: ["claude"])
    answer = '{"loggedIn": false}'
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, answer, ""))
    assert LW._run_claude(["auth", "status", "--json"]) == answer
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "  ", "boom"))
    assert LW._run_claude(["auth", "status", "--json"]) is None
    # A non-zero exit with error text, not an answer, still reads as no answer.
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 2, "error: unknown", ""))
    assert LW.from_cli() is None or not LW.from_cli().get("logged_in")


def test_the_message_says_what_happened_and_what_to_check():
    m = LRC.message({"start": NOW}, {"expires_local": "later"})
    assert "carry on" in m and "queue" in m and "later" in m


# ---- dispatch: the pass, the owner item, the alert, the command ---------------------------------------------------
def _dispatch():
    spec = importlib.util.spec_from_file_location("dispatch_login_test", DISPATCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_pass_files_the_owner_item_once_per_stage_and_closes_it(home, fleet, monkeypatch):
    D = _dispatch()
    entries, paths = fleet
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    monkeypatch.setattr(D.B, "fetch_agents", lambda timeout=None: (entries, None))
    monkeypatch.setattr(D.R, "transcript_path", lambda sid, cwd=None: paths.get(sid))
    monkeypatch.setattr(LW, "_run_claude", lambda argv, timeout=30.0: None)
    calls, alerts = [], []
    monkeypatch.setattr(D.OQ, "run_core", lambda folder, *argv, **kw: calls.append(argv) or
                        (0, json.dumps({"ref": "demo/queue#7"}), ""))
    monkeypatch.setattr(D, "alert_command", lambda: ["demo-alert"])
    monkeypatch.setattr(D, "send_alert", lambda text: alerts.append(text) or "alert sent")
    for e in entries:                                     # nobody signed out yet
        paths[e["sessionId"]].write_text(json.dumps(reply(NOW - 10)) + "\n", encoding="utf-8")
    creds(home, NOW + 5 * DAY)
    r = D.login_pass(now=NOW)
    assert r["login"]["state"] == LW.WARN and calls[-1][:2] == ("owner", "file") and len(alerts) == 1
    D.login_pass(now=NOW + 600)
    assert len(calls) == 1 and len(alerts) == 1           # the same stage, the same day: nothing again
    creds(home, NOW + 1 * DAY)
    D.login_pass(now=NOW + 1200)
    # The end date moved: the old item is closed first, then the new one is filed.
    assert calls[1][:3] == ("owner", "done", "demo/queue#7") and "moved" in calls[1][-1]
    assert len(calls) == 3 and "Sign in to Claude Code again" in calls[-1][3] and len(alerts) == 2
    creds(home, NOW + 40 * DAY)
    D.login_pass(now=NOW + 1800)
    assert calls[-1][:3] == ("owner", "done", "demo/queue#7")
    assert "owner_item" not in LW.load_state()


def test_an_old_item_that_cannot_be_closed_is_retried_not_forgotten(home, fleet, monkeypatch):
    D = _dispatch()
    entries, paths = fleet
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    monkeypatch.setattr(D.B, "fetch_agents", lambda timeout=None: (entries, None))
    monkeypatch.setattr(D.R, "transcript_path", lambda sid, cwd=None: paths.get(sid))
    monkeypatch.setattr(LW, "_run_claude", lambda argv, timeout=30.0: None)
    monkeypatch.setattr(D, "alert_command", lambda: [])
    calls, fail_done = [], {"on": False}
    refs = iter(["demo/queue#%d" % n for n in range(1, 20)])

    def core(folder, *argv, **kw):
        calls.append(argv)
        if argv[1] == "done" and fail_done["on"]:
            return 1, "", "offline"
        return 0, json.dumps({"ref": next(refs)}) if argv[1] == "file" else "", ""
    monkeypatch.setattr(D.OQ, "run_core", core)
    for e in entries:
        paths[e["sessionId"]].write_text(json.dumps(reply(NOW - 10)) + "\n", encoding="utf-8")
    creds(home, NOW + 5 * DAY)
    D.login_pass(now=NOW)
    assert LW.load_state()["owner_item"]["ref"] == "demo/queue#1"
    fail_done["on"] = True                                  # the queue cannot close items for now
    creds(home, NOW + 4 * DAY)
    D.login_pass(now=NOW + 600)
    st = LW.load_state()
    assert st["owner_item"]["ref"] == "demo/queue#2" and st["owner_stale"] == ["demo/queue#1"]
    fail_done["on"] = False
    D.login_pass(now=NOW + 1200)
    assert ("owner", "done", "demo/queue#1") == calls[-1][:3] or \
        any(c[:3] == ("owner", "done", "demo/queue#1") for c in calls[-3:])
    st = LW.load_state()
    assert "owner_stale" not in st and st["owner_item"]["ref"] == "demo/queue#2"


def test_the_pass_reads_the_paused_projects_setting(home, fleet, monkeypatch):
    D = _dispatch()
    entries, paths = fleet
    entries = [{**e, "cwd": "/w/paused-proj"} if e["sessionId"] == "s-paused" else e for e in entries]
    monkeypatch.setattr(D.B, "fetch_agents", lambda timeout=None: (entries, None))
    monkeypatch.setattr(D.R, "transcript_path", lambda sid, cwd=None: paths.get(sid))
    monkeypatch.setattr(LW, "_run_claude", lambda argv, timeout=30.0: None)
    real = D.R.setting
    monkeypatch.setattr(D.R, "setting", lambda k, *a, **kw: "paused-proj" if k == "paused_projects" else real(k, *a, **kw))
    creds(home, NOW + 40 * DAY)
    r = D.login_pass(now=NOW, owner=False)
    assert "s-paused" not in {x["session"] for x in r["recovery"]["targets"]}
    assert any(x["session"] == "s-paused" and "paused" in x["why"] for x in r["recovery"]["skipped"])


def test_login_recover_lists_and_records(home, fleet, monkeypatch, capsys):
    D = _dispatch()
    entries, paths = fleet
    monkeypatch.setattr(D.B, "fetch_agents", lambda timeout=None: (entries, None))
    monkeypatch.setattr(D.R, "transcript_path", lambda sid, cwd=None: paths.get(sid))
    monkeypatch.setattr(LW, "_run_claude", lambda argv, timeout=30.0: None)
    creds(home, NOW + 30 * DAY)
    assert D.main(["login-recover", "--skip", "skipme"]) == 0
    out = capsys.readouterr().out
    assert "demo:main" in out and "Message:" in out and "skipped skipme:main" in out
    assert D.main(["login-recover", "--sent", "demo:main", "nobody-here"]) == 0
    out = capsys.readouterr().out
    assert "recorded as woken: demo:main" in out and "nobody-here" in out
    assert "s-primary" in LW.load_state()["recovery"]["sent"]
    assert D.main(["login-recover", "--sent", "demo:main"]) == 1          # already recorded: nothing twice
    capsys.readouterr()
    creds(home, time.time() - DAY)                         # lapsed: nobody can be woken yet
    assert D.main(["login-recover"]) == 1
    assert "not valid yet" in capsys.readouterr().out


# ---- views and the command ----------------------------------------------------------------------------------------
def test_board_and_health_show_it_and_health_is_not_ok_while_it_needs_the_owner(home):
    from interjector import board as B
    from interjector import health as HL
    creds(home, time.time() + 1 * DAY)
    st = {}
    r = LW.check(state=st, cli=False, save=False)
    r["recovery"] = {"counts": {"delivered": 2, "verified_awake": 1, "no_answer_yet": 1, "still_signed_out": 0},
                     "unverified": ["sub:demo"], "signed_out": [], "still_signed_out": [], "skipped": []}
    st["result"] = r
    LW.save_state(st)
    v = HL.login_view()
    assert v["state"] == LW.URGENT and v["attention"]
    html = B._login_section(v)
    assert "Sign-in" in html and "<ol>" in html and "sub:demo" in html and "1 verified awake" in html
    api = HL.api({"ran": time.time(), "findings": []}, ceiling_of=lambda f: None)
    assert api["ok"] is False and api["login"]["state"] == LW.URGENT
    assert any("BROKEN SOON" in line for line in HL.lines(HL.view({"ran": time.time()})))
    creds(home, time.time() + 40 * DAY)
    st2 = {}
    LW.check(state=st2, cli=False, save=False)
    LW.save_state(st2)
    assert B._login_section(HL.login_view()) == ""


def test_the_status_command(home, monkeypatch, capsys):
    from gnomonkit_cmds import login as LC
    monkeypatch.setattr(LW, "_run_claude", lambda argv, timeout=30.0: None)
    creds(home, time.time() + 40 * DAY)
    assert LC.cmd_status(type("A", (), {"json": False})()) == 0
    assert "valid" in capsys.readouterr().out
    creds(home, time.time() + 5 * DAY)
    assert LC.cmd_status(type("A", (), {"json": True})()) == 3
    data = json.loads(capsys.readouterr().out)
    assert data["state"] == LW.WARN and data["steps"]
    no_leak(data)
    creds(home, time.time() - 60)
    assert LC.cmd_status(type("A", (), {"json": False})()) == 1


def test_the_watch_ships_twice_identically():
    assert (CORE / "hooks" / "gk_loginwatch.py").read_bytes() == (IJ / "hooks" / "gk_loginwatch.py").read_bytes()
