"""Multi-host dispatch: a hosts list, --host over ssh, one merged view, revive at login on Linux and macOS.

Synthetic data only. The machines are made-up names under example.com; `ssh` is a fake script (GNOMONKIT_DISPATCH_SSH)
that answers `claude agents --json --all` and `revive --status --json` from per-destination fixture files and
records every call, so nothing here reaches a real machine.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import hosts as H  # noqa: E402
from interjector import revive as RV  # noqa: E402
from test_session_dispatch import env  # noqa: E402,F401  (a fixture)

FAKE_SSH = r'''import json, os, sys
root = os.environ["FAKE_SSH_ROOT"]
args = sys.argv[1:]
dest, line = args[-2], args[-1]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
with open(os.path.join(root, "calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"args": args, "dest": dest, "line": line, "stdin": stdin}) + "\n")
if dest.startswith("down@"):
    sys.stderr.write("ssh: connect to host down.invalid port 22: Connection refused\n")
    sys.exit(255)
d = os.path.join(root, dest)
def reply(name, default):
    p = os.path.join(d, name)
    sys.stdout.write(open(p, encoding="utf-8").read() if os.path.exists(p) else default)
if "agents --json --all" in line:
    reply("agents.json", "[]")
elif "revive --status --json" in line:
    reply("revive.json", "{}")
else:
    sys.stdout.write("fake: ran on " + dest + "\n")
    sys.exit(int(os.environ.get("FAKE_SSH_EXIT", "0")))
'''

HOSTS = [
    {"name": "alpha", "ssh": "ssh alpha@example.com", "dispatch": "python3 /opt/dispatch.py", "claude": "claude"},
    {"name": "beta", "ssh": "-p 2222 beta@example.com", "dispatch": "dispatch.py", "shell": "posix",
     "start": "~/work dir"},
    {"name": "gamma", "ssh": "down@example.com"},
]


@pytest.fixture
def hosts(env, tmp_path):
    root = tmp_path / "ssh"
    root.mkdir()
    fake = tmp_path / "fake_ssh.py"
    fake.write_text(FAKE_SSH, encoding="utf-8")
    for h in ("alpha@example.com", "beta@example.com"):
        (root / h).mkdir()
    env["env"].update(GNOMONKIT_DISPATCH_SSH=json.dumps([sys.executable, str(fake)]), FAKE_SSH_ROOT=str(root),
                      GNOMONKIT_DISPATCH_HOSTS=json.dumps(HOSTS))

    def calls():
        p = root / "calls.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def put(dest, name, data):
        (root / dest / name).write_text(json.dumps(data), encoding="utf-8")

    env.update(ssh_calls=calls, put=put, root=root)
    return env


def session(i, name, state="working", status="busy", kind="background", wait=None):
    e = {"pid": 900 + i, "cwd": "/srv/p%d" % i, "kind": kind, "startedAt": 1, "id": "rm%02d" % i,
         "sessionId": "7777-%d" % i, "name": name, "status": status, "state": state}
    if wait:
        e.update(status="waiting", waitingFor=wait)
    return e


# ---- the hosts list ---------------------------------------------------------------------------------
def test_the_hosts_list_reads_settings_and_names_the_bad_entries(monkeypatch):
    bad = [{"name": "ok", "ssh": "ok@example.com"}, {"name": "local", "ssh": "x@example.com"},
           {"name": "ok", "ssh": "dup@example.com"}, {"name": "opt", "ssh": "x@example.com -oProxyCommand=y"},
           {"name": "flag", "ssh": "-p 22"}, {"name": "nossh"}, "not a table", {"name": "sh", "ssh": "a@b",
                                                                                  "shell": "fish"}]
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HOSTS", json.dumps(bad))
    hosts, problems = H.load()
    assert [h.name for h in hosts] == ["ok"]
    assert len(problems) == 7
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HOSTS", "not json")
    assert H.load() == ([], ["GNOMONKIT_DISPATCH_HOSTS is not JSON"])


def test_ssh_options_keep_the_destination_last_and_batch_mode_on(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HOSTS", json.dumps(HOSTS))
    beta = H.find("beta")
    argv = H.ssh_argv(beta, "x")
    assert argv[0] == "ssh" and argv[-2:] == ["beta@example.com", "x"]
    assert argv[1:3] == ["-p", "2222"] and "BatchMode=yes" in argv


def test_the_remote_line_quotes_every_argument(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HOSTS", json.dumps(HOSTS))
    beta = H.find("beta")
    line = H.remote_line(beta, beta.dispatch, ["spawn", "my proj", "--task", "a'b; rm -rf /"])
    assert line.startswith("cd ~/'work dir' && dispatch.py spawn 'my proj' --task ")
    assert "'a'\"'\"'b; rm -rf /'" in line
    win = H.Host("w", ("a@b",), "py d.py", "claude", "C:/Work Dir", "windows")
    assert H.remote_line(win, win.dispatch, ["spawn", "my proj"]) == 'cd "C:/Work Dir" && py d.py spawn "my proj"'


# ---- --host --------------------------------------------------------------------------------------
def test_spawn_on_a_host_sends_the_brief_on_stdin_never_in_the_command(hosts):
    secret = "Rotate the widget keys then open a PR."
    rc, out, err = hosts["run"]("spawn", "proj", "--task", "rotate keys", "--prompt", secret, "--host", "alpha",
                                "--role", "primary", "--model", "m1", "--dry-run")
    assert rc == 0, err
    assert "ran on alpha@example.com" in out
    [c] = hosts["ssh_calls"]()
    assert c["stdin"] == secret and secret not in c["line"]
    assert c["line"].startswith("python3 /opt/dispatch.py spawn proj ")
    for flag in ("--task 'rotate keys'", "--role primary", "--model m1", "--dry-run"):
        assert flag in c["line"]
    assert "--prompt" not in c["line"] and "--host" not in c["line"]
    assert hosts["calls"]() == []                       # the local claude was never touched


def test_a_host_command_reads_the_brief_from_a_file_too(hosts, tmp_path):
    f = tmp_path / "brief.md"
    f.write_text("From a file.", encoding="utf-8")
    rc, _, err = hosts["run"]("spawn", "proj", "--task", "t", "--prompt-file", str(f), "--host", "ALPHA")
    assert rc == 0, err
    assert hosts["ssh_calls"]()[0]["stdin"] == "From a file."


def test_a_remote_failure_is_the_exit_code(hosts):
    rc, out, _ = hosts["run"]("spawn", "proj", "--task", "t", "--host", "alpha",
                              env_extra={"FAKE_SSH_EXIT": "2"})
    assert rc == 2 and "ran on" in out


def test_an_unreachable_host_starts_nothing_and_says_so(hosts):
    rc, out, err = hosts["run"]("spawn", "proj", "--task", "t", "--host", "gamma")
    assert rc == 255 and "Connection refused" in err and "nothing was started" in err


def test_an_unknown_host_is_refused_with_the_known_names(hosts):
    rc, _, err = hosts["run"]("spawn", "proj", "--task", "t", "--host", "nope")
    assert rc == 2 and "no host named 'nope'" in err and "alpha, beta, gamma" in err
    assert hosts["ssh_calls"]() == []


def test_handoff_on_a_host_needs_content_and_passes_retire(hosts):
    rc, _, err = hosts["run"]("handoff", "proj", "--host", "alpha")
    assert rc == 2 and "needs its content" in err
    rc, _, err = hosts["run"]("handoff", "proj", "--host", "alpha", "--text", "State: half done.",
                              "--retire", "abc")
    assert rc == 0, err
    [c] = hosts["ssh_calls"]()
    assert c["stdin"] == "State: half done." and "--retire abc" in c["line"] and " handoff proj" in c["line"]


def test_stop_and_revive_go_to_the_host(hosts):
    rc, _, err = hosts["run"]("stop", "abc12", "--host", "alpha", "--dry-run")
    assert rc == 0, err
    rc, _, err = hosts["run"]("revive", "--host", "alpha", "--all", "--at-logon")
    assert rc == 0, err
    lines = [c["line"] for c in hosts["ssh_calls"]()]
    assert lines[0].endswith("dispatch.py stop abc12 --dry-run".replace("dispatch.py", "/opt/dispatch.py"))
    assert lines[1].endswith("revive --all --at-logon")
    rc, _, err = hosts["run"]("revive", "--host", "alpha", "--install")
    assert rc == 2 and "on that machine itself" in err


def test_the_audit_log_records_the_remote_start_without_the_brief(hosts):
    rc, _, err = hosts["run"]("spawn", "proj", "--task", "t", "--prompt", "SECRETBRIEF", "--host", "alpha")
    assert rc == 0, err
    audit = (hosts["home"] / "dispatch" / "audit.jsonl").read_text(encoding="utf-8")
    assert '"host": "alpha"' in audit and "SECRETBRIEF" not in audit


# ---- list and the board -------------------------------------------------------------------------------
def test_list_merges_every_host_with_a_host_column(hosts):
    hosts["agents"]([session(1, "localproj:job")])
    hosts["put"]("alpha@example.com", "agents.json",
                 [session(2, "alphaproj:main"), session(3, "sub:alphaproj/fix", wait="a decision"),
                  dict(session(4, "alphaproj:old"), status=None, pid=None, state="stopped")])
    hosts["put"]("beta@example.com", "agents.json", [session(5, "betaproj:main", status="idle", state="working")])
    rc, out, err = hosts["run"]("list")
    assert rc == 0, err
    assert out.splitlines()[0].split()[0] == "HOST"
    rows = {ln.split()[3]: ln for ln in out.splitlines()[1:] if ln.startswith(("local", "alpha", "beta"))}
    assert set(rows) == {"rm01", "rm02", "rm03", "rm05"}   # the stopped one is hidden without --all
    assert rows["rm03"].startswith("alpha") and "waiting" in rows["rm03"] and "a decision" in rows["rm03"]
    assert rows["rm01"].startswith("local") and rows["rm05"].startswith("beta")
    assert "host gamma: cannot read sessions" in out and "Connection refused" in out
    assert "open alphaproj:main (alpha): Claude app > Code > 'alphaproj:main' (on alpha)" in out
    assert "claude attach rm02" in out and "sub:alphaproj/fix" not in out.split("open ")[1:][0]
    rc, out, _ = hosts["run"]("list", "--all")
    assert "rm04" in out


def test_list_json_adds_the_host_to_every_row(hosts):
    hosts["agents"]([session(1, "localproj:job")])
    hosts["put"]("alpha@example.com", "agents.json", [session(2, "alphaproj:main")])
    rc, out, err = hosts["run"]("list", "--json", "--host", "alpha")
    assert rc == 0, err
    assert sorted((r["host"], r["id"]) for r in json.loads(out)) == [("alpha", "rm02"), ("local", "rm01")]
    assert [c["dest"] for c in hosts["ssh_calls"]()] == ["alpha@example.com"]   # only the one asked for


def test_list_local_asks_no_host(hosts):
    hosts["agents"]([session(1, "localproj:job")])
    rc, out, err = hosts["run"]("list", "--local")
    assert rc == 0, err
    assert hosts["ssh_calls"]() == [] and "HOST" not in out


def test_without_hosts_list_is_what_it_was(env):
    env["agents"]([session(1, "localproj:job")])
    rc, out, err = env["run"]("list")
    assert rc == 0, err
    assert "HOST" not in out.splitlines()[0]


def test_list_shows_which_sessions_a_host_revived_and_which_it_could_not(hosts):
    hosts["put"]("alpha@example.com", "agents.json", [session(2, "alphaproj:main")])
    hosts["put"]("alpha@example.com", "revive.json", {"ran": "2026-01-01T00:00:00Z", "summary": "1 resumed, 1 failed",
        "rows": [{"id": "rm02", "name": "alphaproj:main", "action": "resumed"},
                 {"id": "rm09", "name": "alphaproj:lost", "action": "error",
                  "reason": "its transcript is not on this machine"}]})
    rc, out, _ = hosts["run"]("list")
    assert "alpha after the restart: 1 resumed, 1 failed" in out
    assert "not revived: alphaproj:lost: its transcript is not on this machine" in out


def test_revive_status_reads_the_last_run(env):
    rc, out, err = env["run"]("revive", "--status", "--json")
    assert rc == 0, err
    assert json.loads(out) == {"ran": None, "summary": "", "rows": [], "restart": {}, "primaries": {},
                               "primary_skips": [], "not_resumed": []}
    rc, out, err = env["run"]("revive", "--status")
    assert rc == 0 and "has not run" in out
    (env["home"] / "dispatch").mkdir(exist_ok=True)
    (env["home"] / "dispatch" / "revive.json").write_text(json.dumps(
        {"ran": "2026-01-01T00:00:00Z", "summary": "1 failed",
         "rows": [{"id": "x1", "name": "p:j", "action": "refused", "reason": "its folder is not there"}]}),
        encoding="utf-8")
    rc, out, err = env["run"]("revive", "--status")
    assert rc == 0, err
    assert "not revived: p:j: its folder is not there" in out


def test_the_board_counts_a_waiting_session_on_a_host(hosts):
    hosts["agents"]([])
    hosts["put"]("alpha@example.com", "agents.json", [session(3, "sub:alphaproj/fix", wait="a decision")])
    hosts["put"]("alpha@example.com", "revive.json", {"summary": "1 failed", "rows": [
        {"id": "rm09", "name": "alphaproj:lost", "action": "error", "reason": "no transcript"}]})
    r = subprocess.run([sys.executable, "-m", "interjector", "board", "--json"], capture_output=True, text=True,
                       cwd=str(ROOT / "plugins" / "interjector"), env=hosts["env"], encoding="utf-8")
    assert r.returncode == 0, r.stderr
    board = json.loads(r.stdout.splitlines()[0])
    assert board["counts"]["waiting"] == 1
    by = {h["host"]: h for h in board["hosts"]}
    assert by["alpha"]["sessions"][0]["waitingFor"] == "a decision"
    assert by["gamma"]["error"] and by["alpha"]["revived"][0]["reason"] == "no transcript"
    from interjector import board as B
    page = B.render(board)
    assert "On alpha" in page and "Not revived: alphaproj:lost: no transcript" in page
    assert "1 session needs you" in page


# ---- revive at login on Linux and macOS ------------------------------------------------------------
@pytest.fixture
def dispatch_module(monkeypatch):
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_systemd_unit_runs_the_launcher_once_a_minute_after_login():
    unit = RV.systemd_unit("/usr/bin/python 3", PurePosixPath("/home/u/.gnomonkit/dispatch/revive_at_logon.py"))
    assert 'ExecStart="/usr/bin/python 3" "/home/u/.gnomonkit/dispatch/revive_at_logon.py"' in unit
    assert f"ExecStartPre=/bin/sleep {RV.LOGON_DELAY_S}" in unit and "WantedBy=default.target" in unit


def test_the_launchd_agent_runs_at_load():
    import plistlib
    plist = plistlib.loads(RV.launchd_plist("/usr/bin/python3", PurePosixPath("/Users/u/gk/revive_at_logon.py")))
    assert plist["RunAtLoad"] is True and plist["Label"] == RV.PLIST_LABEL
    assert plist["ProgramArguments"][-2:] == ["/usr/bin/python3", "/Users/u/gk/revive_at_logon.py"]


@pytest.mark.parametrize("platform,needle", [("linux", "systemctl --user enable"), ("darwin", "launchctl bootstrap")])
def test_install_dry_run_writes_nothing(dispatch_module, monkeypatch, tmp_path, capsys, platform, needle):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    assert dispatch_module.install_revive(True, platform=platform) == 0
    assert needle in capsys.readouterr().out
    assert not (tmp_path / "gk").exists() and not (tmp_path / "home").exists()


def test_install_and_uninstall_a_systemd_unit(dispatch_module, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    ran = []
    monkeypatch.setattr(dispatch_module, "scheduler_refusal", lambda: "")     # the runner is faked below
    monkeypatch.setattr(dispatch_module, "_run_quiet", lambda cmd: (ran.append(cmd), (0, ""))[1])
    assert dispatch_module.install_revive(False, platform="linux") == 0
    unit = tmp_path / "cfg" / "systemd" / "user" / RV.UNIT_NAME
    assert unit.is_file() and (tmp_path / "gk" / "dispatch" / "revive_at_logon.py").is_file()
    assert ["systemctl", "--user", "enable", RV.UNIT_NAME] in ran and "enable-linger" in capsys.readouterr().out
    assert dispatch_module.install_revive(False, remove=True, platform="linux") == 0
    assert not unit.exists() and ["systemctl", "--user", "disable", RV.UNIT_NAME] in ran


def test_a_failing_enable_is_reported(dispatch_module, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(dispatch_module, "scheduler_refusal", lambda: "")     # the runner is faked below
    monkeypatch.setattr(dispatch_module, "_run_quiet", lambda cmd: (1, "no bus"))
    assert dispatch_module.install_revive(False, platform="linux") == 1
    assert "no bus" in capsys.readouterr().err
