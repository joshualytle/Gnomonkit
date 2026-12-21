"""The guard-block log (gk_blocks.record / alerts) and where it shows: every refusing hook writes one line,
repeated refusals turn into a "guard is blocking" line in `dispatch.py list`, and block messages ask the
blocked session to report a block that looks wrong.

Synthetic data only: made-up session ids, a temp Gnomonkit home and log; payloads are Python objects.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(CORE / "hooks"))
import gk_blocks as B  # noqa: E402

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NOW = 1_800_000_000.0
SID_A = "aaaa0000-0000-4000-8000-00000000000a"
SID_B = "bbbb0000-0000-4000-8000-00000000000b"


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "blocks.jsonl"
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(path))
    return path


def rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


# ---- record --------------------------------------------------------------------------------------
def test_record_writes_one_text_free_line(log):
    assert B.record("grants", "Unlisted Address!", SID_A, "message", now=NOW)
    (r,) = rows(log)
    assert r == {"ts": NOW, "block": "grants", "rule": "unlisted-address", "session": SID_A, "target": "message"}


def test_record_keeps_labels_short_and_plain(log):
    B.record("grants", "x" * 500 + " C:/some/path secret=abc", "s" * 200, "t" * 200, now=NOW)
    (r,) = rows(log)
    assert len(r["rule"]) <= 48 and "/" not in r["rule"] and "=" not in r["rule"]
    assert len(r["session"]) <= 64 and len(r["target"]) <= 48


def test_record_falls_back_to_the_session_variable(log, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID_B)
    B.record("heredoc", "backslash", None, "shell", now=NOW)
    assert rows(log)[0]["session"] == SID_B


def test_holds_are_not_logged(log):
    for hold in B.HOLDS:
        assert not B.record(hold, "x", SID_A, "turn", now=NOW)
    assert not log.exists()


def test_log_off_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", "off")
    assert B.log_path() is None
    assert not B.record("grants", "x", SID_A, "message", now=NOW)
    assert B.alerts(NOW) == []


def test_default_log_sits_in_the_gnomonkit_home(tmp_path, monkeypatch):
    monkeypatch.delenv("GNOMONKIT_BLOCK_LOG")
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    assert B.log_path() == str(tmp_path / "gk" / B.LOG_NAME)


def test_record_never_raises(tmp_path, monkeypatch):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(blocker / "sub" / "log.jsonl"))
    assert B.record("grants", "x", SID_A, "message", now=NOW) is False


def test_the_log_is_trimmed_to_its_newer_half(log, monkeypatch):
    monkeypatch.setattr(B, "LOG_MAX_BYTES", 2000)
    for i in range(60):
        B.record("grants", "r%d" % i, SID_A, "message", now=NOW + i)
    got = rows(log)
    assert log.stat().st_size < 2000 + 200
    assert got[-1]["rule"] == "r59" and got[0]["rule"] != "r0"     # whole lines, newest kept


# ---- alerts --------------------------------------------------------------------------------------
# ---- the refused call's summary -------------------------------------------------------------------
LITERAL_PART = 40


def _token():
    """A made-up token in the shape of a hosting-service token, built from fragments."""
    return "gh" + "p_" + "Zq7Wx3" * 6


def _long_literal():
    return "".join("abcdefghijklmnopqrstuvwxyz0123456789"[(i * 7) % 36] for i in range(200))


def shell(cmd, sid=SID_A):
    return {"tool_name": "Bash", "session_id": sid, "tool_input": {"command": cmd}}


def test_a_refused_shell_call_logs_a_scrubbed_capped_summary(log):
    tok, long_lit = _token(), _long_literal()
    quoted = "'" + "word " * 12 + "'"
    cmd = "curl -H 'Authorization: Bearer " + tok + "' https://example.invalid/v1 && echo " + long_lit \
        + " && python -c " + quoted + " " + "pad " * 80
    assert B.record("interlock", "demo", SID_A, "shell", now=NOW, payload=shell(cmd))
    text = log.read_text(encoding="utf-8")
    assert tok not in text and tok[4:20] not in text
    assert long_lit[:LITERAL_PART] not in text and "word word word word" not in text
    (r,) = rows(log)
    assert r["summary"].startswith("Bash: curl -H") and len(r["summary"]) <= B.SUMMARY_MAX
    assert r["summary"].endswith("...") and "[long literal]" in r["summary"]
    assert r["target"] == "shell"                                   # the label is unchanged


def test_a_secret_word_in_a_short_command_is_scrubbed(log):
    secret = "Hx" + "9q" + "Lm4v"
    B.record("op_token", "no-token", SID_A, "shell", now=NOW, payload=shell("op read --pass" + "word=" + secret))
    (r,) = rows(log)
    assert secret not in json.dumps(r) and r["summary"].startswith("Bash: op read")


@pytest.mark.parametrize("prefix,secret", [
    ("aws configure set aws_" + "secret_access_key ", "wJalr" + "XUtnFEMI/K7MDENG/bPxRfi" + "CYEXAMPLEKEY"),
    ("curl -X POST https://hooks.example.invalid/services/T000/B000/", "aB3dE5fG7h" + "I9jK1lM3nO5pQ7"),
    ("export DB_" + "PASS=", "Zz9yy" + "8xx7"),
], ids=["named-argument", "url-path", "env-assignment"])
def test_secrets_the_shared_scrubbing_misses_are_removed(log, prefix, secret):
    B.record("interlock", "demo", SID_A, "shell", now=NOW, payload=shell(prefix + secret + " && echo done"))
    text = log.read_text(encoding="utf-8")
    assert secret not in text and secret[-8:] not in text and "echo done" in text


def test_an_ordinary_long_path_keeps_its_parts(log):
    B.record("interlock", "demo", SID_A, "shell", now=NOW,
             payload=shell("python vendor/tools/AppData/Local/Programs/Python/Python313/tool.py"))
    assert "Programs/Python/Python313/tool.py" in rows(log)[0]["summary"]


def test_a_refused_powershell_call_logs_its_command(log):
    B.record("interlock", "demo", SID_A, "shell", now=NOW,
             payload={"tool_name": "PowerShell", "tool_input": {"command": "Remove-Item -Recurse demo"}})
    assert rows(log)[0]["summary"] == "PowerShell: Remove-Item -Recurse demo"


def test_a_refused_non_shell_call_logs_its_target_scrubbed(log):
    secret = "Q9w8" + "e7r6t5y4"
    B.record("protected_files", "grants", SID_A, "file", now=NOW,
             payload={"tool_name": "Write", "tool_input": {"file_path": "notes/api_" + "key=" + secret,
                                                           "content": "body text"}})
    B.record("grants", "no-grant", SID_A, "message", now=NOW,
             payload={"tool_name": "SendMessage", "tool_input": {"to": "demo-peer", "message": "body text"}})
    B.record("protected_files", "grants", SID_A, "file", now=NOW,
             payload={"tool_name": "Edit", "tool_input": {"file_path": "notes/" + _long_literal()}})
    w, m, e = rows(log)
    assert w["summary"].startswith("Write: notes/") and secret not in json.dumps(w)
    assert m["summary"] == "SendMessage: demo-peer"
    assert e["summary"] == "Edit: notes/[long literal]"
    assert "body text" not in log.read_text(encoding="utf-8")


def test_a_call_with_only_a_tool_logs_the_tool(log):
    B.record("history_check", "answered-before", SID_A, "question", now=NOW,
             payload={"tool_name": "AskUserQuestion", "tool_input": {}})
    assert rows(log)[0]["summary"] == "AskUserQuestion"


def test_a_summary_that_cannot_be_scrubbed_is_not_written(log, monkeypatch):
    tok = _token()

    def broken(_s):
        raise RuntimeError("scrubber unavailable")
    monkeypatch.setattr(B, "_scrub_text", broken)
    assert B.record("interlock", "demo", SID_A, "shell", now=NOW, payload=shell("echo " + tok))
    (r,) = rows(log)
    assert "summary" not in r and tok not in log.read_text(encoding="utf-8")


def test_a_missing_scrubber_module_writes_no_summary(log, monkeypatch):
    monkeypatch.setitem(sys.modules, "gk_prefs", None)          # makes `import gk_prefs` raise ImportError
    assert B.record("interlock", "demo", SID_A, "shell", now=NOW, payload=shell("echo plain"))
    assert "summary" not in rows(log)[0]


def test_odd_payloads_give_no_summary_and_never_raise(log):
    for p in (None, "text", [], {}, {"tool_name": ""}, {"tool_input": "x"}):
        assert B.summarize(p) is None
    assert B.record("interlock", "demo", SID_A, "shell", now=NOW, payload={"tool_input": "x"})
    assert "summary" not in rows(log)[0]


# ---- the repeated-block report ---------------------------------------------------------------------
def test_the_repeated_block_report_shows_the_newest_summaries(log):
    for i, word in enumerate(("one", "two", "three", "four")):
        B.record("grants", "no-grant", (SID_A, SID_B)[i % 2], "message", now=NOW - 40 + i,
                 payload={"tool_name": "SendMessage", "tool_input": {"to": "peer-" + word}})
    (a,) = B.alerts(NOW)
    assert a["recent"] == ["SendMessage: peer-four", "SendMessage: peer-three", "SendMessage: peer-two"]
    (line,) = B.alert_lines(NOW)
    assert line.startswith("guard is blocking:")
    assert line.endswith("; recent: `SendMessage: peer-four` | `SendMessage: peer-three` | `SendMessage: peer-two`")
    assert "peer-one" not in line


def test_a_format_rule_report_shows_its_summaries_too(log):
    for i in range(3):
        B.record("heredoc", "backslash", SID_A, "shell", now=NOW - 10 + i, payload=shell("cat <<EOF step%d" % i))
    (line,) = B.alert_lines(NOW)
    assert line.startswith("agent stuck on a format rule") and "recent: `Bash: cat <<EOF step2`" in line


def test_old_rows_without_a_summary_still_load_and_report(log):
    old = {"ts": NOW - 50, "block": "grants", "rule": "no-grant", "session": SID_A, "target": "message"}
    log.write_text(json.dumps(old) + "\n" + json.dumps(dict(old, ts=NOW - 40, session=SID_B)) + "\n",
                   encoding="utf-8")
    assert len(B.recent(NOW)) == 2
    assert B.alerts(NOW) == [{"block": "grants", "rule": "no-grant", "count": 2, "sessions": 2}]
    (line,) = B.alert_lines(NOW)
    assert "recent:" not in line
    B.record("grants", "no-grant", SID_A, "message", now=NOW - 5, payload={"tool_name": "SendMessage",
                                                                          "tool_input": {"to": "peer-x"}})
    assert B.alerts(NOW)[0]["recent"] == ["SendMessage: peer-x"]     # only rows that have one are shown


def test_dispatch_list_shows_the_summaries(log):
    D = _dispatch()
    import time
    for i, s in enumerate((SID_A, SID_B)):
        B.record("grants", "no-grant", s, "message", now=time.time() - 5 + i,
                 payload={"tool_name": "SendMessage", "tool_input": {"to": "peer-%d" % i}})
    (line,) = D.guard_alert_lines()
    assert "recent: `SendMessage: peer-1` | `SendMessage: peer-0`" in line


def test_one_block_is_no_alert(log):
    B.record("grants", "no-grant", SID_A, "message", now=NOW)
    assert B.alerts(NOW) == [] and B.alert_lines(NOW) == []


def test_same_rule_in_two_sessions_alerts(log):
    B.record("grants", "no-grant", SID_A, "message", now=NOW - 60)
    B.record("grants", "no-grant", SID_B, "message", now=NOW - 30)
    assert B.alerts(NOW) == [{"block": "grants", "rule": "no-grant", "count": 2, "sessions": 2}]
    (line,) = B.alert_lines(NOW)
    assert line.startswith("guard is blocking: Gnomonkit's orchestration grants (rule no-grant)")
    assert "2 times in 2 sessions" in line and str(log) in line


@pytest.mark.parametrize("rule", ["unlisted-address", "dispatch-unidentified"])
def test_a_correct_refusal_repeating_is_no_alert(log, rule):
    # A message to a session that has ended, or a dispatch call whose caller cannot be identified, is the guard
    # working as designed (its refusal names the way out), so repeats of it are not a probable guard bug.
    for i, s in enumerate((SID_A, SID_B, SID_A, SID_B)):
        B.record("grants", rule, s, "message", now=NOW - i)
    assert B.alerts(NOW) == [] and B.alert_lines(NOW) == []
    assert ("grants", rule) in B.CORRECT_REFUSALS


def test_a_correct_refusal_rule_from_another_block_still_alerts(log):
    # The exemption is for the pair (block, rule), not for the rule's name alone.
    B.record("protected_files", "unlisted-address", SID_A, "file", now=NOW - 2)
    B.record("protected_files", "unlisted-address", SID_B, "file", now=NOW - 1)
    assert [a["rule"] for a in B.alerts(NOW)] == ["unlisted-address"]


def test_three_times_in_one_session_alerts(log):
    for i in range(3):
        B.record("grants", "no-grant", SID_A, "message", now=NOW - i)
    (a,) = B.alerts(NOW)
    assert (a["count"], a["sessions"]) == (3, 1)


def test_different_rules_are_counted_apart(log):
    B.record("grants", "no-grant", SID_A, "message", now=NOW)
    B.record("grants", "unlisted-address", SID_A, "message", now=NOW)
    B.record("heredoc", "backslash", SID_A, "shell", now=NOW)
    assert B.alerts(NOW) == []


def test_blocks_older_than_the_hour_do_not_count(log):
    B.record("grants", "no-grant", SID_A, "message", now=NOW - 4000)
    B.record("grants", "no-grant", SID_B, "message", now=NOW - 3700)
    B.record("grants", "no-grant", SID_B, "message", now=NOW - 10)
    assert B.alerts(NOW) == []


def test_a_damaged_log_line_is_skipped(log):
    log.write_text("not json\n[1]\n", encoding="utf-8")
    for s in (SID_A, SID_B):
        B.record("grants", "no-grant", s, "message", now=NOW)
    assert B.alerts(NOW)[0]["sessions"] == 2


# ---- the block message ----------------------------------------------------------------------------
def test_refusals_ask_to_report_a_wrong_block_and_holds_do_not():
    for b in B.BLOCKS:
        f = B.footer(b["id"])
        assert (B.REPORT in f) == (b["id"] not in B.HOLDS and not b.get("format")), b["id"]
        assert (B.REPORT_FORMAT in f) == bool(b.get("format")), b["id"]
    assert "primary" in B.REPORT and "guard bug" in B.REPORT


def test_the_format_rule_footer_reads_as_written():
    # Compared with literal text, not the constant itself, so a slip in the wording shows.
    assert B.REPORT_FORMAT == ("This is a format rule, not a fault: write the text to a file and pass the file, "
                               "as the message says.")


def test_the_two_plugin_copies_are_equal():
    assert (CORE / "hooks" / "gk_blocks.py").read_bytes() == (IJ / "hooks" / "gk_blocks.py").read_bytes()


# ---- the hooks write it ---------------------------------------------------------------------------
def _env(home, log_path):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GNOMONKIT_") and not k.startswith("CLAUDE")}
    e.update(HOME=str(home), USERPROFILE=str(home), GNOMONKIT_HOME=str(home / ".gnomonkit"),
             GNOMONKIT_PERSONAL_PROFILE=str(home / "personal.toml"), GNOMONKIT_BLOCK_LOG=str(log_path))
    return e


def _hook(script, payload, home, log_path):
    r = subprocess.run([sys.executable, str(script)], input=json.dumps(payload), capture_output=True, text=True,
                       encoding="utf-8", env=_env(home, log_path), creationflags=NOWIN)
    return r.returncode, r.stderr


BS = chr(92)


@pytest.mark.parametrize("script,payload,block,rule,target", [
    (CORE / "hooks" / "heredoc_guard.py",
     {"tool_name": "Bash", "session_id": SID_A, "tool_input": {"command": "cat <<EOF\na" + BS + "nb\nEOF"}},
     "heredoc", "backslash", "shell"),
    (CORE / "hooks" / "destructive_interlock.py",
     {"tool_name": "Bash", "session_id": SID_A, "tool_input": {"command": "git push --force origin main"}},
     "interlock", None, "shell"),
    (CORE / "hooks" / "grants_guard.py",
     {"tool_name": "Write", "session_id": SID_A, "cwd": ".", "tool_input": {"file_path": "x/grants.toml"}},
     "protected_files", "grants", "file"),
], ids=["heredoc", "interlock", "grants_guard"])
def test_a_refusing_hook_logs_its_block(tmp_path, script, payload, block, rule, target):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    log_path = tmp_path / "log.jsonl"
    rc, err = _hook(script, payload, home, log_path)
    assert rc == 2 and (B.REPORT_FORMAT if block == "heredoc" else B.REPORT) in err
    (r,) = rows(log_path)
    assert r["block"] == block and r["session"] == SID_A and r["target"] == target
    if rule:
        assert r["rule"] == rule
    # The labels never carry the call's text; the summary names the tool and what it refused.
    labels = json.dumps({k: v for k, v in r.items() if k != "summary"})
    assert "grants.toml" not in labels and "origin main" not in labels
    assert r["summary"].startswith(payload["tool_name"] + ": ")
    assert ("x/grants.toml" if script.name == "grants_guard.py" else payload["tool_input"]["command"].split()[0]) \
        in r["summary"]


def test_a_refusing_hook_keeps_a_token_and_a_long_literal_out_of_the_log(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    log_path = tmp_path / "log.jsonl"
    tok, long_lit = _token(), _long_literal()
    cmd = "git push --force origin main && echo " + tok + " " + long_lit
    rc, _ = _hook(CORE / "hooks" / "destructive_interlock.py",
                  {"tool_name": "Bash", "session_id": SID_A, "tool_input": {"command": cmd}}, home, log_path)
    assert rc == 2
    text = log_path.read_text(encoding="utf-8")
    assert tok not in text and tok[4:20] not in text and long_lit[:LITERAL_PART] not in text
    (r,) = rows(log_path)
    assert r["summary"].startswith("Bash: git push --force") and len(r["summary"]) <= B.SUMMARY_MAX


def test_a_hook_that_lets_a_call_through_logs_nothing(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    log_path = tmp_path / "log.jsonl"
    rc, _ = _hook(CORE / "hooks" / "heredoc_guard.py",
                  {"tool_name": "Bash", "session_id": SID_A, "tool_input": {"command": "cat <<EOF\nplain\nEOF"}},
                  home, log_path)
    assert rc == 0 and not log_path.exists()


def test_grants_guard_rules_name_the_refusal_without_its_text():
    spec = importlib.util.spec_from_file_location("grants_guard_rules", CORE / "hooks" / "grants_guard.py")
    GG = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(GG)
    assert GG.rule_of("session:'x:y' looks like another session's address, but no listed session matches it") \
        == "unlisted-address"
    assert GG.rule_of(GG.FAILED) == "failed" and GG.block_of(GG.FAILED) == "fail_closed"
    assert GG.rule_of("session:the session list (`claude agents --json --all`) can't be read, so ...") \
        == "list-unreadable"
    assert GG.rule_of("session:BLOCKED ... no grant allows it") == "no-grant"
    assert GG.rule_of("trust") == "trust" and GG.block_of("trust") == "protected_files"
    assert GG.target_of({"tool_name": "SendMessage"}) == "message"


# ---- dispatch.py list --------------------------------------------------------------------------------
def _dispatch():
    sys.path.insert(0, str(IJ / "hooks"))
    spec = importlib.util.spec_from_file_location(
        "dispatch_skill_block_log", IJ / "skills" / "session-dispatch" / "dispatch.py")
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    return D


def test_dispatch_list_prints_the_alert(log):
    D = _dispatch()
    assert D.guard_alert_lines() == []
    import time
    for s in (SID_A, SID_B):
        B.record("grants", "no-grant", s, "message", now=time.time() - 5)
    (line,) = D.guard_alert_lines()
    assert line.startswith("guard is blocking:")
    text = (IJ / "skills" / "session-dispatch" / "dispatch.py").read_text(encoding="utf-8")
    body = text[text.index("def cmd_list("):text.index("def cmd_needs_owner(")]
    assert "guard_alert_lines()" in body


def test_a_dispatch_grant_refusal_is_logged_and_a_dry_run_is_not(log):
    D = _dispatch()
    D.GrantRefused("dry run: refused: no grant allows it")
    assert not log.exists()
    D.GrantRefused("refused: no grant allows it")
    (r,) = rows(log)
    assert (r["block"], r["rule"], r["target"]) == ("grants", "dispatch", "dispatch")
