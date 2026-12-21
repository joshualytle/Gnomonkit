"""`dispatch.py archive`: finished dispatch-started sessions older than an age leave the session list.

Synthetic data only, on the fixtures of test_session_cleanup: throwaway repositories, made-up session ids and a
fake `claude` that records every call, including `rm`. Nothing here can reach a real session.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import test_session_cleanup as T
from test_session_cleanup import bg, env, gone, rec, sid, tab  # noqa: F401  (env is the shared fixture)

OLD = "2026-01-02T00:00:00Z"
FAKE_WITH_RM = T.FAKE_CLAUDE.replace('elif args[:1] == ["stop"]:',
                                     'elif args[:1] in (["stop"], ["rm"]):')


@pytest.fixture
def rm_claude(monkeypatch):
    monkeypatch.setattr(T, "FAKE_CLAUDE", FAKE_WITH_RM)


def rms(env):
    return [c for c in env["calls"]() if c[:1] == ["rm"]]


def now_iso(days_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days_ago * 86400))


def test_a_dry_run_counts_and_removes_nothing(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    rc, out, err = env["run"]("archive", "--older-than", "7")
    assert rc == 0, (out, err)
    assert "would archive: bg01" in out and "1 would be archived, 0 kept" in out and "Dry run" in out
    assert rms(env) == []


def test_apply_copies_the_transcript_then_removes_and_logs(rm_claude, env, tmp_path):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    proj = tmp_path / "cfg" / "projects" / "x"
    proj.mkdir(parents=True)
    (proj / (sid(1) + ".jsonl")).write_text('{"type":"user"}\n', encoding="utf-8")
    rc, out, err = env["run"]("archive", "--older-than", "7", "--apply")
    assert rc == 0, (out, err)
    assert rms(env) == [["rm", "bg01"]]
    assert (tmp_path / "home" / ".gnomonkit" / "dispatch" / "archive" / (sid(1) + ".jsonl")).is_file()
    assert (proj / (sid(1) + ".jsonl")).is_file()           # the original is not ours to touch
    assert "1 archived, 0 failed" in out
    assert any(a.get("event") == "archive" and a.get("result") == "archived" for a in env["audit"]())
    assert env["roles"]()["bg01"].get("archived")


def test_a_recent_finish_is_kept(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=now_iso(1), stopped=now_iso(1))})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply", "--all")
    assert rc == 0 and rms(env) == []
    assert "only 1.0 days ago" in out and "0 archived" in out


def test_never_a_running_session_a_tab_or_an_unreported_one(rm_claude, env):
    r = env["repo"]
    env["roles"]({
        "bg01": rec("sub", r, 1, done=OLD),                                  # reported done, still running
        "bg02": rec("sub", r, 2, stopped=OLD),                               # stopped without reporting done
        "s3": rec("sub", r, 3, done=OLD, stopped=OLD, client="vscode", bg=False),   # a tab
        "bg04": rec("primary", r, 4, stopped=OLD),                           # a primary that was not retired
        "bg05": rec("sub", r, 5, done=OLD, stopped=OLD),                     # qualifies, no end time kept below
    })
    env["agents"]([bg(1, r), gone(2, r), tab(3, r), gone(4, r), gone(6, r)])   # 5 is not listed at all
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply", "--all")
    assert rc == 0, out
    assert rms(env) == []
    for why in ("still running", "not finished", "close its tab", "was not retired", "not in the session list"):
        assert why in out, (why, out)


def test_a_session_dispatch_did_not_start_is_never_listed(rm_claude, env):
    env["roles"]({})
    env["agents"]([gone(9, env["repo"])])
    rc, out, _ = env["run"]("archive", "--older-than", "1", "--apply")
    assert rc == 0 and rms(env) == []
    assert "nothing to archive" in out


def test_a_retired_background_primary_qualifies(rm_claude, env):
    env["roles"]({"bg04": rec("primary", env["repo"], 4, retired=OLD)})
    env["agents"]([gone(4, env["repo"])])
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg04"]]


def test_unfinished_work_keeps_the_session(rm_claude, env):
    wt = env["worktree"]("job", "feat/job", commit=True, label=sid(1))     # a commit not on main
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, wt)])
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply", "--no-fetch", "--all")
    assert rc == 0, out
    assert rms(env) == [] and "unfinished work remains" in out


def test_a_failed_removal_is_reported_and_the_rest_go_on(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD),
                  "bg02": rec("sub", env["repo"], 2, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"]), gone(2, env["repo"])])
    bad = T.FAKE_CLAUDE.replace('elif args[:1] in (["stop"], ["rm"]):',
                                'elif args[:1] == ["rm"] and args[1] == "bg01":\n    sys.exit(4)\n'
                                'elif args[:1] in (["stop"], ["rm"]):')
    assert bad != T.FAKE_CLAUDE
    fake = Path(json.loads(os.environ["GNOMONKIT_CLAUDE_CMD"])[1])
    fake.write_text(bad, encoding="utf-8")          # the fixture already wrote the plain one
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply")
    assert rc == 1, out
    assert len(rms(env)) == 2 and "1 archived, 1 failed" in out


def test_the_default_age_is_the_setting_else_fourteen_days(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=now_iso(10), stopped=now_iso(10))})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--json")
    assert json.loads(out)["older_than_days"] == 14 and json.loads(out)["rows"][0]["action"] == "keep"
    rc, out, _ = env["run"]("archive", "--json", GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS="5")
    assert json.loads(out)["older_than_days"] == 5 and json.loads(out)["rows"][0]["action"] == "archive"


def test_sweep_archives_only_when_the_age_is_set(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0 and rms(env) == [] and "Archive" not in out
    rc, out, _ = env["run"]("sweep", "--apply", "--no-fetch", GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS="7")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg01"]] and "Archive (older than 7 days): 1 archived" in out


def test_a_sweep_dry_run_counts_the_archive_without_removing(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("sweep", "--no-fetch", GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS="7")
    assert rc == 0 and rms(env) == [] and "1 would be archived" in out


def test_finished_archives_a_recent_finish_and_one_with_no_end_time(rm_claude, env):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=now_iso(0.01), stopped=now_iso(0.01)),
                  "bg02": rec("sub", r, 2, done=OLD),                    # reported done, no stop time kept
                  "bg03": rec("sub", r, 3, stopped=now_iso(0.01))})      # stopped without reporting: not finished
    env["agents"]([gone(1, r), gone(2, r), gone(3, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply")
    assert rc == 0, out
    assert sorted(rms(env)) == [["rm", "bg01"], ["rm", "bg02"]]
    assert "Finished, any age: 2 archived" in out


def test_finished_still_keeps_a_running_sub(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD)})
    env["agents"]([bg(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert rc == 0 and rms(env) == [] and "still running" in out


# ---- #598: the list can reach empty --------------------------------------------------------------------------------

@pytest.fixture
def quick(env, monkeypatch):
    """The machine started long ago (revive has had its turn) and no grace after a session ends."""
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOOT_TIME", "1000")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ORPHAN_GRACE_MINUTES", "0")


def test_all_groups_the_kept_sessions_by_reason_with_a_count(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=OLD), "bg02": rec("sub", r, 2, done=OLD),
                  "s3": rec("sub", r, 3, done=OLD, stopped=OLD, client="vscode", bg=False)})
    env["agents"]([bg(1, r), bg(2, r), tab(3, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--all")
    assert rc == 0, out
    assert "Kept (3), by reason:" in out
    assert "  2  still running" in out and "  1  an interactive session" in out


def old_folder(path, days=3):
    """A plain folder (no git) whose every file and folder was last changed `days` ago."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "notes.txt").write_text("old notes\n", encoding="utf-8")
    t = time.time() - days * 86400
    for p in [*path.rglob("*"), path]:
        os.utime(p, (t, t))
    return path


def test_an_ended_session_dispatch_did_not_start_is_listed_and_cleared_only_on_request(rm_claude, env, quick,
                                                                                         tmp_path):
    r = env["repo"]
    plain = old_folder(tmp_path / "elsewhere" / "plain")
    env["roles"]({})
    env["agents"]([gone(9, plain), bg(8, r), tab(7, r)])        # ended, running, a tab: none has a record
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert rc == 0, out
    assert rms(env) == []                                       # never without asking for it
    assert "not started by dispatch" in out and "--unrecorded" in out
    rc, out, _ = env["run"]("tick-closeout", "--json")
    assert rms(env) == []                                       # nor by the tick
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg09"]]                         # the running one and the tab stay
    assert any(a.get("event") == "archive" and a.get("session") == "bg09" for a in env["audit"]())
    assert "bg09" not in env["roles"]()                         # no record is made up for it


def test_an_unrecorded_session_with_unfinished_work_is_kept(rm_claude, env, quick):
    wt = env["worktree"]("job", "feat/job", commit=True, label=sid(9))     # a commit not on main
    env["roles"]({})
    env["agents"]([gone(9, wt)])
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [] and "unfinished work remains" in out


def test_a_record_whose_session_left_the_list_is_closed_once_not_listed_every_run(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=OLD, stopped=OLD),                 # finished, row gone
                  "bg02": rec("sub", r, 2, done=OLD, stopped=OLD, archived=OLD),   # archived before
                  "bg04": rec("primary", r, 4, started=OLD)})                      # newest primary, row gone
    env["agents"]([bg(9, r)])                                   # the list answered: one unrelated session runs
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert rc == 0, out
    assert rms(env) == []                                       # nothing to remove: only records to close
    store = env["roles"]()
    assert store["bg01"].get("archived") and not store["bg04"].get("archived")
    assert "job-2" not in out                                   # archived before: not listed at all
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert "job-1" not in out and "job-2" not in out            # closed records are not listed again
    assert "job-4" in out                                       # the newest primary's record is kept, with why


def test_an_empty_session_list_closes_no_record(rm_claude, env, quick):
    """An empty answer from `claude agents` (a rate limit, a start-up race) is not proof every session is gone."""
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=OLD, stopped=OLD),
                  "bg03": rec("primary", r, 3, retired=OLD)})
    env["agents"]([])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert rc == 0, out
    store = env["roles"]()
    assert not store["bg01"].get("archived") and not store["bg03"].get("archived")
    assert "came back empty" in out
    rc, txt, _ = env["run"]("tick-closeout", "--json")
    assert not any(v.get("archived") for v in env["roles"]().values())


def test_a_record_that_just_ended_is_not_closed_yet(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=now_iso(0.001), stopped=now_iso(0.001))})
    env["agents"]([bg(9, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert rc == 0, out
    assert not env["roles"]()["bg01"].get("archived") and "not in the session list" in out


def test_an_unrecorded_session_in_a_repository_no_record_names_keeps_its_work(rm_claude, env, quick, tmp_path):
    other = tmp_path / "elsewhere" / "loose-repo"
    env["git"](tmp_path, "init", "-q", "-b", "main", str(other))
    (other / "notes.txt").write_text("unpushed\n", encoding="utf-8")
    env["git"](other, "add", "-A")
    env["git"](other, "commit", "-q", "-m", "local only")             # on no remote
    sub = other / "deeper"
    sub.mkdir()
    env["roles"]({})
    env["agents"]([gone(9, sub)])                                      # it ran in a subfolder
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [] and "unfinished work remains" in out


def test_an_unrecorded_session_in_a_dirty_subfolder_of_a_worktree_is_kept(rm_claude, env, quick):
    wt = env["worktree"]("loose", "feat/loose", dirty=True)
    sub = wt / "pkg"
    sub.mkdir()
    env["roles"]({})
    env["agents"]([gone(9, sub)])
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [] and "unfinished work remains" in out


def test_an_unrecorded_session_whose_folder_cannot_be_reached_or_was_recently_active_is_kept(rm_claude, env, quick,
                                                                                            tmp_path):
    env["roles"]({})
    recent = dict(gone(8, old_folder(tmp_path / "elsewhere" / "quiet")), startedAt=int(time.time() * 1000))
    env["agents"]([gone(9, tmp_path / "missing-drive" / "folder"), recent])
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == []
    assert "could not be checked" in out and "started or active" in out


def test_an_unrecorded_session_whose_folder_was_removed_is_cleared(rm_claude, env, quick, tmp_path):
    env["roles"]({})
    env["agents"]([gone(9, tmp_path / "no-such-folder")])      # the folder above it exists: provably gone
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg09"]]


def test_an_unrecorded_folder_with_a_recent_change_or_a_repository_below_is_kept(rm_claude, env, quick, tmp_path):
    fresh = old_folder(tmp_path / "elsewhere" / "fresh")
    (fresh / "deep").mkdir()
    (fresh / "deep" / "draft.txt").write_text("written today\n", encoding="utf-8")
    holder = old_folder(tmp_path / "elsewhere" / "holder")
    env["git"](tmp_path, "init", "-q", "-b", "main", str(holder / "inner"))
    t = time.time() - 3 * 86400
    for p in [*holder.rglob("*"), holder]:
        os.utime(p, (t, t))
    env["roles"]({})
    env["agents"]([gone(9, fresh), gone(8, holder)])
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == []
    assert "changed" in out and "a git repository" in out


def test_archive_never_runs_git_in_an_unrecorded_sessions_folders(rm_claude, env, quick, tmp_path):
    """Every place a folder can name a command for git (its own config, an included file, a worktree's config,
    a submodule's config, a repository nested below it, a worktree labelled for the session): none may run.
    Archive does not run git in a session's folder at all."""
    git = env["git"]
    marker = tmp_path / "ran.txt"
    script = tmp_path / "planted.py"
    script.write_text("import sys\nopen(%r, 'a').write('ran\\n')\nsys.stdout.write(sys.stdin.read())\n"
                      % str(marker), encoding="utf-8")
    cmd = '"%s" "%s"' % (Path(sys.executable).as_posix(), script.as_posix())
    places = tmp_path / "places"
    # 1. local config; 2. an included config file; 3. a worktree's own config
    local = places / "local"
    git(tmp_path, "init", "-q", "-b", "main", str(local))
    git(local, "config", "core.fsmonitor", cmd)
    inc = places / "included"
    git(tmp_path, "init", "-q", "-b", "main", str(inc))
    git(tmp_path, "config", "-f", (places / "extra.cfg").as_posix(), "core.fsmonitor", cmd)
    git(inc, "config", "include.path", (places / "extra.cfg").as_posix())
    wtc = places / "wt-main"
    git(tmp_path, "init", "-q", "-b", "main", str(wtc))
    (wtc / "a.txt").write_text("a\n", encoding="utf-8")
    git(wtc, "add", "-A")
    git(wtc, "commit", "-q", "-m", "a")
    git(wtc, "config", "extensions.worktreeConfig", "true")
    git(wtc, "worktree", "add", "-q", "-b", "side", str(places / "wt-side"))
    git(places / "wt-side", "config", "--worktree", "core.fsmonitor", cmd)
    # 4. a submodule's own config, with a file status would have to rehash
    src = places / "sm-src"
    git(tmp_path, "init", "-q", "-b", "main", str(src))
    (src / "a.txt").write_text("one\n", encoding="utf-8")
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "first")
    sup = places / "sup"
    git(tmp_path, "init", "-q", "-b", "main", str(sup))
    git(sup, "-c", "protocol.file.allow=always", "submodule", "add", "-q", src.as_posix(), "sm")
    git(sup / "sm", "config", "filter.ev.clean", cmd)
    (sup / "sm" / ".gitattributes").write_text("* filter=ev\n", encoding="utf-8")
    (sup / "sm" / "b.txt").write_text("new\n", encoding="utf-8")
    git(sup / "sm", "add", "b.txt")
    (sup / "sm" / "b.txt").write_text("old\n", encoding="utf-8")
    # 5. a repository nested below a plain folder; 6. a worktree labelled for a session that ran in a plain folder
    holder = places / "holder"
    git(tmp_path, "init", "-q", "-b", "main", str(holder / "inner"))
    git(holder / "inner", "config", "core.fsmonitor", cmd)
    git(env["repo"], "config", "core.fsmonitor", cmd)
    # 7. the project's own repository, which the check asks `git check-ignore --no-index` about (#991): every
    # command its config can name, directly and through an includeIf file
    for key in ("core.sshCommand", "core.pager", "core.editor", "core.askPass", "sequence.editor"):
        git(env["repo"], "config", key, cmd)
    git(tmp_path, "config", "-f", (places / "cond.cfg").as_posix(), "core.fsmonitor", cmd)
    git(tmp_path, "config", "-f", (places / "cond.cfg").as_posix(), "core.pager", cmd)
    git(env["repo"], "config", "includeIf.gitdir:**.path", (places / "cond.cfg").as_posix())
    git(tmp_path, "config", "-f", (places / "filter.cfg").as_posix(), "filter.ev.clean", cmd)
    git(env["repo"], "config", "include.path", (places / "filter.cfg").as_posix())
    env["worktree"]("labelled", "feat/labelled", dirty=True, label=sid(6))
    labelled = env["repo"].parent / "demo-repo.worktrees" / "labelled"
    (labelled / ".gitattributes").write_text("* filter=ev\n", encoding="utf-8")
    (labelled / "build.log").write_text("x\n", encoding="utf-8")
    plain = old_folder(places / "plain")
    t = time.time() - 3 * 86400
    for p in [*holder.rglob("*"), holder]:
        os.utime(p, (t, t))
    if marker.exists():
        marker.unlink()                                          # setup itself ran the filter once
    env["roles"]({})
    env["agents"]([gone(1, local), gone(2, inc), gone(3, places / "wt-side"), gone(4, sup), gone(5, holder),
                   gone(6, plain)])
    rc, out, _ = env["run"]("archive", "--finished", "--unrecorded", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert not marker.exists(), marker.read_text(encoding="utf-8")
    assert rms(env) == []                                        # each one is kept, with why
    # Five are in repositories dispatch does not know: kept unread. The labelled worktree is in the project's own
    # repository: read from its files (no git in it), so it is kept for what it holds, not as unreadable (#991).
    assert out.count("could not be checked") >= 5
    assert "uncommitted change(s) in the worktree" in out


# ---- the folder check's edges (files only, bounded, unsure means keep) --------------------------------------------

def _ar():
    from interjector import archive as AR
    return AR


def test_a_folder_that_cannot_be_reached_is_not_taken_as_removed(env, tmp_path, monkeypatch):
    AR = _ar()
    parent = tmp_path / "parent"
    (parent / "other").mkdir(parents=True)
    gone_dir = parent / "job"
    now = time.time()
    assert AR._folder_state(str(gone_dir), now, 3600) == []          # provably removed: the parent lists without it
    real = os.lstat

    def denied(p, *a, **k):
        if os.path.normcase(os.path.abspath(str(p))) == os.path.normcase(str(gone_dir)):
            raise PermissionError(13, "denied")
        return real(p, *a, **k)
    monkeypatch.setattr(AR.os, "lstat", denied)
    assert "could not be checked" in AR._folder_state(str(gone_dir), now, 3600)[0]
    monkeypatch.setattr(AR.os, "lstat", real)
    empty = tmp_path / "mnt"
    empty.mkdir()
    assert "could not be checked" in AR._folder_state(str(empty / "share"), now, 3600)[0]   # unmounted?
    monkeypatch.setattr(AR.os.path, "ismount", lambda p: os.path.normcase(str(p)) == os.path.normcase(str(parent)))
    assert "could not be checked" in AR._folder_state(str(gone_dir), now, 3600)[0]          # a mount point


def test_the_folder_walk_never_follows_a_link_and_is_bounded_in_time(env, tmp_path, monkeypatch):
    AR = _ar()
    outside = old_folder(tmp_path / "outside")
    inside = old_folder(tmp_path / "inside")
    link = inside / "elsewhere"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True,
                       creationflags=T.NO_WINDOW)
    else:
        os.symlink(str(outside), str(link))
    t = time.time() - 3 * 86400
    os.utime(inside, (t, t))
    left = AR._folder_state(str(inside), time.time(), 3600)
    assert left and "link" in left[0]
    plain = old_folder(tmp_path / "plain")
    assert AR._folder_state(str(plain), time.time(), 3600) == []
    assert "in time" in AR._folder_state(str(plain), time.time(), 3600, budget_s=0)[0]


def test_the_unrecorded_check_runs_no_process_in_a_sessions_folder(env, tmp_path, monkeypatch):
    """A session with no record that ran in a linked worktree under the worktrees root, its repository
    labelled for nothing: deciding to keep it must not start any process there."""
    AR = _ar()
    from interjector import cleanup as C
    wt = env["worktree"]("theirs", "feat/theirs", commit=True)
    calls = []
    real = subprocess.run

    def spy(args, *a, **k):
        calls.append([str(x) for x in args] + [str(k.get("cwd") or "")])
        return real(args, *a, **k)
    monkeypatch.setattr(subprocess, "run", spy)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOOT_TIME", "1000")
    ctx = C.Ctx(entries=[gone(9, wt)], store={}, alive=lambda e: False, fetch=False, by="test")
    rows = AR.plan(ctx, 0.0, finished=True, unrecorded="archive", grace_s=0)
    assert [r["action"] for r in rows] == ["keep"]
    norm = os.path.normcase(str(wt))
    assert not [c for c in calls if any(os.path.normcase(x).startswith(norm) for x in c)], calls


def test_a_closed_record_whose_session_is_listed_again_is_reopened(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=OLD, stopped=OLD, archived=OLD, closed_gone=True)})
    env["agents"]([bg(1, r)])                                    # resumed: it runs again
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert rc == 0, out
    got = env["roles"]()["bg01"]
    assert not got.get("archived") and not got.get("closed_gone") and rms(env) == []


def test_a_duplicate_row_is_removed_so_the_session_can_be(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=OLD, stopped=OLD)})
    twin = dict(gone(2, r), name="s1", sessionId=sid(1))        # a second row of the same session, no record
    env["agents"]([gone(1, r), twin])
    dup = T.FAKE_CLAUDE.replace(
        'elif args[:1] in (["stop"], ["rm"]):',
        'elif args[:2] == ["rm", "bg01"] and \'["rm", "bg02"]\' not in open(os.path.join(state, '
        '"calls.jsonl"), encoding="utf-8").read():\n    sys.exit(1)\n'
        'elif args[:1] in (["stop"], ["rm"]):')
    assert dup != T.FAKE_CLAUDE
    Path(json.loads(os.environ["GNOMONKIT_CLAUDE_CMD"])[1]).write_text(dup, encoding="utf-8")
    rc, out, _ = env["run"]("archive", "--finished", "--apply")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg01"], ["rm", "bg02"], ["rm", "bg01"]]
    assert "1 archived, 0 failed" in out and env["roles"]()["bg01"].get("archived")


def test_a_duplicate_row_with_a_process_or_another_record_is_never_removed(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=OLD, stopped=OLD),
                  "bg03": rec("primary", r, 3, started="2026-01-05T00:00:00Z")})   # its project's newest
    starting = {k: v for k, v in gone(6, r).items()}
    starting.update(name="s1", sessionId=sid(1), state="working")                  # no pid yet: starting
    env["agents"]([gone(1, r), dict(bg(2, r), name="s1", sessionId=sid(1)), dict(gone(3, r), name="s1"),
                   dict(gone(5, r), name="s1"),                    # same name and folder, another session
                   starting])
    bad = T.FAKE_CLAUDE.replace('elif args[:1] in (["stop"], ["rm"]):',
                                'elif args[:2] == ["rm", "bg01"]:\n    sys.exit(1)\n'
                                'elif args[:1] in (["stop"], ["rm"]):')
    Path(json.loads(os.environ["GNOMONKIT_CLAUDE_CMD"])[1]).write_text(bad, encoding="utf-8")
    rc, out, _ = env["run"]("archive", "--finished", "--apply")
    assert rc == 1, out
    assert rms(env) == [["rm", "bg01"]] and "1 failed" in out   # running, recorded, other and starting rows left


def test_only_marks_no_other_superseded_primary_retired(rm_claude, env, quick):
    r = env["repo"]
    wt = env["worktree"]("lead", "feat/lead", commit=True, label=sid(1))
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD),
                  "bg02": rec("primary", r, 2, started="2026-01-05T00:00:00Z"),
                  "bg04": rec("sub", r, 4, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, wt), bg(2, r), gone(4, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--only", "bg04", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg04"]]
    assert not env["roles"]()["bg01"].get("retired")             # not named: left as it was


def test_a_superseded_primary_with_unfinished_work_is_marked_retired_but_kept(rm_claude, env, quick):
    r = env["repo"]
    wt = env["worktree"]("lead", "feat/lead", commit=True, label=sid(1))
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD),
                  "bg02": rec("primary", r, 2, started="2026-01-05T00:00:00Z")})
    env["agents"]([gone(1, wt), bg(2, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [] and "unfinished work remains" in out
    got = env["roles"]()["bg01"]
    assert got.get("retired_by") == "superseded" and not got.get("archived")
    assert not env["roles"]()["bg02"].get("retired")           # the newest primary is never touched
