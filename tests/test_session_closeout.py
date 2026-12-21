"""`dispatch.py closeout`: a close-out review per project before its old sessions are archived.

Synthetic data only, on the fixtures of test_session_cleanup: throwaway repositories, made-up session ids and a
fake `claude` that records every call, including `rm`. Nothing here can reach a real session.
"""
import json
import subprocess

import pytest

import test_session_cleanup as T
from test_session_cleanup import bg, env, gone, rec, sid  # noqa: F401  (env is the shared fixture)

OLD = "2026-01-02T00:00:00Z"
FAKE_WITH_RM = T.FAKE_CLAUDE.replace('elif args[:1] == ["stop"]:',
                                     'elif args[:1] in (["stop"], ["rm"]):')


@pytest.fixture
def rm_claude(monkeypatch):
    monkeypatch.setattr(T, "FAKE_CLAUDE", FAKE_WITH_RM)


def rms(env):
    return [c for c in env["calls"]() if c[:1] == ["rm"]]


def state(env):
    p = env["home"] / "dispatch" / "closeout.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def note_texts(env, i):
    return [json.loads(p.read_text(encoding="utf-8")) for p in env["notes"](i)]


def other_repo(env, name="other-repo"):
    repo = env["repo"].parent / name
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, creationflags=T.NO_WINDOW)
    (repo / "README.md").write_text("other\n", encoding="utf-8")
    env["git"](repo, "add", "-A")
    env["git"](repo, "commit", "-q", "-m", "first")
    return repo


def one_project(env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD),
                  "bg05": rec("primary", env["repo"], 5)})
    env["agents"]([gone(1, env["repo"]), bg(5, env["repo"])])


def test_closeout_writes_and_delivers_a_note_and_archives_nothing(rm_claude, env):
    one_project(env)
    rc, out, err = env["run"]("closeout", "--no-fetch")
    assert rc == 0, (out, err)
    assert rms(env) == []
    st = state(env)
    assert len(st) == 1
    (row,) = st.values()
    assert row["status"] == "delivered" and row["sessions"] == ["bg01"] and not row.get("reviewed")
    note = (env["home"] / "dispatch" / "closeout").glob("*.md")
    text = "\n".join(p.read_text(encoding="utf-8") for p in note)
    assert "sub:demo-repo/job-1" in text and "closeout --reviewed" in text
    assert len(env["notes"](5)) == 1                       # in the primary's inbox
    assert "demo-repo" in out and "waiting" in out.lower()


def test_a_second_run_sends_nothing_again_and_apply_waits_for_the_reply(rm_claude, env):
    one_project(env)
    env["run"]("closeout", "--no-fetch")
    rc, out, err = env["run"]("closeout", "--no-fetch", "--apply")
    assert rc == 0, (out, err)
    assert rms(env) == [] and len(env["notes"](5)) == 1
    assert "no reply yet" in out and "demo-repo" in out


def test_a_reply_lets_apply_archive_only_the_sessions_the_note_listed(rm_claude, env):
    one_project(env)
    env["run"]("closeout", "--no-fetch")
    rc, out, err = env["run"]("closeout", "--reviewed", "--project", str(env["repo"]), "--note", "all checked")
    assert rc == 0, (out, err)
    row = next(iter(state(env).values()))
    assert row["reviewed"] and row["review_note"] == "all checked"
    # A sub that finished after the note went out is not in it, so it is not archived in this round.
    store = env["roles"]()
    store["bg02"] = rec("sub", env["repo"], 2, done=OLD, stopped=OLD)
    env["roles"](store)
    env["agents"]([gone(1, env["repo"]), gone(2, env["repo"]), bg(5, env["repo"])])
    rc, out, err = env["run"]("closeout", "--no-fetch", "--apply")
    assert rc == 0, (out, err)
    assert rms(env) == [["rm", "bg01"]]
    assert next(iter(state(env).values()))["archived"]
    assert "1 archived" in out
    # The next run starts a new round for the one that finished later, on the same project row.
    rc, out, err = env["run"]("closeout", "--no-fetch")
    assert rc == 0, (out, err)
    st = state(env)
    assert len(st) == 1 and next(iter(st.values()))["sessions"] == ["bg02"]
    assert len(env["notes"](5)) == 2 and rms(env) == [["rm", "bg01"]]


def test_without_apply_a_replied_project_is_only_reported(rm_claude, env):
    one_project(env)
    env["run"]("closeout", "--no-fetch")
    env["run"]("closeout", "--reviewed", "--project", str(env["repo"]))
    rc, out, _ = env["run"]("closeout", "--no-fetch")
    assert rc == 0 and rms(env) == []
    assert "closeout --apply" in out


def test_only_projects_that_replied_are_archived_and_the_rest_are_named(rm_claude, env):
    other = other_repo(env)
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD),
                  "bg02": rec("sub", other, 2, done=OLD, stopped=OLD, name="sub:other-repo/job-2"),
                  "bg05": rec("primary", env["repo"], 5),
                  "bg06": rec("primary", other, 6, name="primary:other-repo")})
    env["agents"]([gone(1, env["repo"]), gone(2, other), bg(5, env["repo"]), bg(6, other)])
    rc, out, err = env["run"]("closeout", "--no-fetch")
    assert rc == 0, (out, err)
    assert len(state(env)) == 2 and len(env["notes"](5)) == 1 and len(env["notes"](6)) == 1
    env["run"]("closeout", "--reviewed", "--project", str(other))
    rc, out, err = env["run"]("closeout", "--no-fetch", "--apply")
    assert rc == 0, (out, err)
    assert rms(env) == [["rm", "bg02"]]
    assert "no reply yet" in out and "demo-repo" in out
    rc, out, _ = env["run"]("closeout", "--no-fetch", "--json")
    got = json.loads(out)
    assert [p["name"] for p in got["waiting"]] == ["demo-repo"]


def test_dry_run_writes_and_delivers_nothing(rm_claude, env):
    one_project(env)
    rc, out, err = env["run"]("closeout", "--no-fetch", "--dry-run")
    assert rc == 0, (out, err)
    assert state(env) == {} and env["notes"](5) == [] and rms(env) == []
    assert not (env["home"] / "dispatch" / "closeout").exists()
    assert "sub:demo-repo/job-1" in out and "Dry run" in out


def test_with_no_primary_running_the_note_waits_and_goes_out_on_a_later_run(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD),
                  "bg05": rec("primary", env["repo"], 5)})
    env["agents"]([gone(1, env["repo"]), gone(5, env["repo"])])
    rc, out, err = env["run"]("closeout", "--no-fetch")
    assert rc == 0, (out, err)
    row = next(iter(state(env).values()))
    assert row["status"] == "pending" and "no primary" in out
    env["agents"]([gone(1, env["repo"]), bg(5, env["repo"])])
    rc, out, err = env["run"]("closeout", "--no-fetch")
    assert rc == 0, (out, err)
    assert next(iter(state(env).values()))["status"] == "delivered" and len(env["notes"](5)) == 1


def test_a_reply_with_no_note_out_is_refused(rm_claude, env):
    one_project(env)
    rc, out, err = env["run"]("closeout", "--reviewed", "--project", str(env["repo"]))
    assert rc == 2 and "no close-out note" in err
    assert state(env) == {}


def test_the_note_names_kept_work_and_what_was_handed_off(rm_claude, env):
    wt = env["worktree"]("job", "feat/job", commit=True, label=sid(3))      # a commit not on main
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD),
                  "bg03": rec("sub", env["repo"], 3, done=OLD, stopped=OLD),
                  "bg05": rec("primary", env["repo"], 5)})
    env["agents"]([gone(1, env["repo"]), gone(3, wt), bg(5, env["repo"])])
    led = env["home"] / "dispatch" / "handoffs.json"
    led.write_text(json.dumps({"session:bg09": {"status": "delivered", "to": "primary:demo-repo",
                                                "at": OLD, "brief": "brief-9.md", "project": str(env["repo"]),
                                                "item": "x", "kind": "session", "from": "sub:demo-repo/job-9"}}),
                   encoding="utf-8")
    rc, out, err = env["run"]("closeout", "--no-fetch")
    assert rc == 0, (out, err)
    row = next(iter(state(env).values()))
    assert row["sessions"] == ["bg01"]                     # bg03 left work behind, so it is kept
    text = (env["home"] / "dispatch" / "closeout").glob("*.md")
    text = "\n".join(p.read_text(encoding="utf-8") for p in text)
    assert "feat/job" in text and "sub:demo-repo/job-9" in text and "brief-9.md" in text


def test_a_project_with_nothing_finished_gets_no_note(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1),
                  "bg05": rec("primary", env["repo"], 5)})
    env["agents"]([bg(1, env["repo"]), bg(5, env["repo"])])
    rc, out, err = env["run"]("closeout", "--no-fetch")
    assert rc == 0, (out, err)
    assert state(env) == {} and env["notes"](5) == []
    assert "nothing to close out" in out
