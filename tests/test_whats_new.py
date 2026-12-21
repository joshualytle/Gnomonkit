"""What is new after an update (plugins/core/hooks/whats_new.py, gnomonkit_cmds/_whatsnew.py, the
`whats-new` command and scripts/release_notes.py).

Synthetic data only: a made-up plugin cache, marketplace, settings and notes under tmp_path; the
developer's own Gnomonkit home, Claude config and profile are never read.
"""
import json
import os
import shutil
import subprocess
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _whatsnew as W  # noqa: E402
import release_notes as RN  # noqa: E402
import trailer_check as TC  # noqa: E402

MARKET = "synthmarket"


def note(versions, text, attention=None, ask=None, date="2030-01-01"):
    e = {"versions": versions, "date": date, "note": text}
    if attention:
        e["attention"] = attention
    if ask:
        e["ask"] = ask
    return e


NOTES = [
    note({"core": "2.0.0"}, "Old news from before the base.", date="2030-01-01"),
    note({"core": "2.1.0", "interjector": "3.1.0"}, "The queue now names what holds a job.", date="2030-01-02"),
    note({"core": "2.2.0"}, "Guards now fail closed.", attention="behaviour-change", date="2030-01-03"),
    note({"core": "2.3.0"}, "Windows jobs can run hidden.", ask=[{"key": "queue.hidden_desktop", "os": ["windows"]}],
         date="2030-01-04"),
    note({"core": "2.3.0"}, "A quiet switch for this notice.", ask=[{"key": "notices.whats_new", "os": []}],
         date="2030-01-04"),
    note({"interjector": "3.2.0"}, "Handoffs carry their subs.", date="2030-01-05"),
]


def make_core(tmp_path, version, notes=NOTES):
    """A copy of the core plugin's what-is-new parts in a cache-shaped folder, at `version`."""
    root = tmp_path / "claude" / "plugins" / "cache" / MARKET / "core" / version
    if not root.exists():
        shutil.copytree(os.path.join(CORE, "gnomonkit_cmds"), root / "gnomonkit_cmds",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(CORE, "hooks"), root / "hooks",
                        ignore=shutil.ignore_patterns("__pycache__", "test_*"))
        shutil.copy(os.path.join(CORE, "gnomonkit.py"), root / "gnomonkit.py")
        (root / ".claude-plugin").mkdir()
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "core", "version": version}))
        (root / "whats-new").mkdir()
        (root / "whats-new" / "notes.json").write_text(json.dumps({"format": 1, "entries": notes}))
    return root


def set_installed(tmp_path, interjector=None):
    home = tmp_path / "claude"
    (home / "plugins").mkdir(parents=True, exist_ok=True)
    enabled = {"core@" + MARKET: True}
    plugins = {}
    if interjector:
        enabled["interjector@" + MARKET] = True
        plugins["interjector@" + MARKET] = [{"scope": "user", "version": interjector}]
    (home / "settings.json").write_text(json.dumps({"enabledPlugins": enabled}))
    (home / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": plugins}))


def env_for(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_", "CLAUDE_CODE_"))}
    env["GNOMONKIT_HOME"] = str(tmp_path / "gk")
    env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "claude")
    env["GNOMONKIT_PERSONAL_PROFILE"] = str(tmp_path / "personal.toml")
    env.update(extra)
    return env


def hook(tmp_path, version, interjector=None, source="startup", **extra):
    """Run the copied hook at `version` as a session start; its JSON output, or None when it printed nothing."""
    root = make_core(tmp_path, version)
    set_installed(tmp_path, interjector)
    work = tmp_path / "project"
    work.mkdir(exist_ok=True)
    r = subprocess.run([sys.executable, str(root / "hooks" / "whats_new.py")],
                       input=json.dumps({"hook_event_name": "SessionStart", "source": source, "cwd": str(work)}),
                       capture_output=True, text=True, env=env_for(tmp_path, **extra), cwd=str(work), timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def seen(tmp_path):
    p = tmp_path / "gk" / "whats-new" / "seen.json"
    return json.loads(p.read_text()) if p.exists() else None


# ---- the session-start notice --------------------------------------------------------------------
def test_first_install_shows_nothing_and_records(tmp_path):
    assert hook(tmp_path, "2.0.0", interjector="3.0.0") is None
    assert seen(tmp_path)["versions"] == {"core": "2.0.0", "interjector": "3.0.0"}
    assert hook(tmp_path, "2.0.0", interjector="3.0.0") is None      # and nothing on the next start either


def test_single_update_shows_once(tmp_path):
    hook(tmp_path, "2.0.0")
    out = hook(tmp_path, "2.1.0")
    msg = out["systemMessage"]
    assert "core 2.0.0 -> 2.1.0" in msg
    assert "The queue now names what holds a job." in msg
    assert "Old news" not in msg and "Guards now fail closed" not in msg
    assert "/reload-plugins" in msg                      # sessions already open keep the old hooks
    assert "WHAT IS NEW" in out["hookSpecificOutput"]["additionalContext"]
    assert hook(tmp_path, "2.1.0") is None               # never repeated
    assert hook(tmp_path, "2.1.0", source="resume") is None


def test_vscode_is_told_to_reopen_tabs(tmp_path):
    hook(tmp_path, "2.0.0")
    msg = hook(tmp_path, "2.1.0", CLAUDE_CODE_ENTRYPOINT="claude-vscode")["systemMessage"]
    assert "reopen" in msg and "/reload-plugins" not in msg


def test_skipped_versions_grouped_attention_first(tmp_path):
    hook(tmp_path, "2.0.0", interjector="3.0.0")
    msg = hook(tmp_path, "2.3.0", interjector="3.2.0")["systemMessage"]
    assert "core 2.0.0 -> 2.3.0" in msg and "interjector 3.0.0 -> 3.2.0" in msg
    lines = msg.splitlines()
    assert lines[1] == "Needs your attention:"
    assert "[behaviour change] Guards now fail closed." in lines[2]
    for text in ("The queue now names", "Windows jobs can run hidden", "Handoffs carry their subs"):
        assert text in msg
    assert "core 2.1.0, interjector 3.1.0:" in msg       # grouped under the release that brought it
    assert "Old news" not in msg


def test_long_update_is_capped_with_a_pointer(tmp_path):
    many = [note({"core": "2.%d.0" % i}, "Change number %d." % i, date="2030-02-%02d" % i) for i in range(1, 21)]
    root = make_core(tmp_path, "2.0.0", notes=many)
    assert root
    hook(tmp_path, "2.0.0")
    make_core(tmp_path, "2.20.0", notes=many)
    msg = hook(tmp_path, "2.20.0")["systemMessage"]
    shown = msg.count("Change number")
    assert W.MIN_OTHERS <= shown < 20
    assert len(msg.splitlines()) <= W.MAX_LINES + 3      # head, pointer and reload lines on top of the notes
    assert "(+%d more:" % (20 - shown) in msg and "whats-new" in msg
    assert "Change number 20." in msg                    # newest first


def test_delta_onboarding_asks_an_unset_setting_on_its_os(tmp_path):
    hook(tmp_path, "2.0.0")
    ctx = hook(tmp_path, "2.3.0")["hookSpecificOutput"]["additionalContext"]
    assert "notices.whats_new" not in ctx                # the label is asked, not the key
    assert "What is new after an update" in ctx          # the notices.whats_new question
    assert "profile\" set" in ctx or "profile set" in ctx
    hidden = C.SCHEMA_BY_KEY.get("queue.hidden_desktop")
    if hidden is not None:
        assert (hidden.label in ctx) == (sys.platform == "win32")


def test_delta_onboarding_skips_a_setting_already_chosen(tmp_path):
    (tmp_path / "personal.toml").write_text('[notices]\nwhats_new = "all"\n', encoding="utf-8")
    hook(tmp_path, "2.0.0")
    out = hook(tmp_path, "2.3.0")
    assert "What is new after an update" not in out["hookSpecificOutput"]["additionalContext"]


def test_notice_off_records_but_says_nothing(tmp_path):
    (tmp_path / "personal.toml").write_text('[notices]\nwhats_new = "off"\n', encoding="utf-8")
    hook(tmp_path, "2.0.0")
    assert hook(tmp_path, "2.2.0") is None
    assert seen(tmp_path)["versions"]["core"] == "2.2.0"  # turning it on later does not replay old notes


def test_attention_mode_shows_only_attention_items(tmp_path):
    (tmp_path / "personal.toml").write_text('[notices]\nwhats_new = "attention"\n', encoding="utf-8")
    hook(tmp_path, "2.0.0")
    msg = hook(tmp_path, "2.2.0")["systemMessage"]
    assert "Guards now fail closed" in msg and "The queue now names" not in msg
    hook(tmp_path, "2.0.0")                               # an older project install says nothing
    (tmp_path / "gk" / "whats-new" / "seen.json").unlink()
    hook(tmp_path, "2.0.0")
    assert hook(tmp_path, "2.1.0") is None                # nothing needing attention: silent


@pytest.mark.parametrize("var", ["GNOMONKIT_NO_ONBOARDING", "CLAUDE_CODE_REMOTE"])
def test_unwatched_sessions_neither_show_nor_record(tmp_path, var):
    hook(tmp_path, "2.0.0")
    assert hook(tmp_path, "2.1.0", **{var: "1"}) is None
    assert seen(tmp_path)["versions"]["core"] == "2.0.0"  # the user's own next session still tells them
    assert hook(tmp_path, "2.1.0") is not None


def test_compact_and_clear_say_nothing(tmp_path):
    hook(tmp_path, "2.0.0")
    assert hook(tmp_path, "2.1.0", source="compact") is None
    assert hook(tmp_path, "2.1.0", source="clear") is None
    assert hook(tmp_path, "2.1.0") is not None


def test_older_install_in_another_project_says_nothing(tmp_path):
    hook(tmp_path, "2.0.0")
    assert hook(tmp_path, "2.2.0") is not None
    assert hook(tmp_path, "2.1.0") is None
    assert seen(tmp_path)["versions"]["core"] == "2.2.0"


def test_existing_user_before_the_feature_uses_session_snapshots(tmp_path):
    snaps = tmp_path / "gk" / "freshness" / "sessions"
    snaps.mkdir(parents=True)
    (snaps / "old.json").write_text(json.dumps({"versions": {"core@" + MARKET: "2.1.0"}}))
    (snaps / "older.json").write_text(json.dumps({"versions": {"core@" + MARKET: "2.0.0"}}))
    msg = hook(tmp_path, "2.2.0")["systemMessage"]
    assert "core 2.1.0 -> 2.2.0" in msg and "Guards now fail closed" in msg and "The queue now" not in msg


def test_two_sessions_starting_at_once_show_it_once(tmp_path):
    hook(tmp_path, "2.0.0")
    make_core(tmp_path, "2.1.0")
    results = []

    def one():
        results.append(hook(tmp_path, "2.1.0"))

    threads = [threading.Thread(target=one) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for r in results if r) == 1


def test_a_stale_lock_is_broken(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    os.makedirs(W.state_dir())
    lock = os.path.join(W.state_dir(), "lock")
    open(lock, "w").close()
    os.utime(lock, (1, 1))
    with W.Lock(wait=0.2) as held:
        assert held.held
    assert not os.path.exists(lock)


def test_a_held_lock_leaves_the_notice_to_its_holder(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    W.write_seen({"core": "2.0.0"})
    with W.Lock():
        assert W.claim({"core": "2.1.0"}) == (None, False)
    assert W.read_seen() == {"core": "2.0.0"}


def test_bad_notes_are_dropped(tmp_path):
    d = tmp_path / "notes"
    d.mkdir()
    (d / "a.json").write_text(json.dumps({"entries": [
        {"versions": {"core": "1.0.0"}, "note": "Fine."},
        {"versions": {"core": "x"}, "note": "Bad version."},
        {"versions": {"nope": "1.0.0"}, "note": "Unknown plugin."},
        {"versions": {"core": "1.0.1"}, "note": "Bad\x07text", "attention": "whatever",
         "ask": [{"key": "no.such_key"}]},
    ]}))
    (d / "b.json").write_text("not json")
    notes = W.load_notes(str(d))
    assert [n["note"] for n in notes] == ["Bad text", "Fine."]
    assert "attention" not in notes[0] and "ask" not in notes[0]


# ---- the command ------------------------------------------------------------------------------
def gk(tmp_path, root, *args):
    r = subprocess.run([sys.executable, str(root / "gnomonkit.py"), *args], capture_output=True, text=True,
                       env=env_for(tmp_path), cwd=str(tmp_path / "project"), timeout=60)
    return r.returncode, r.stdout + r.stderr


def test_command_lists_last_update_and_all(tmp_path):
    hook(tmp_path, "2.0.0")
    hook(tmp_path, "2.2.0")
    root = make_core(tmp_path, "2.2.0")
    code, out = gk(tmp_path, root, "whats-new")
    assert code == 0 and "last update" in out and "Guards now fail closed" in out and "Old news" not in out
    code, out = gk(tmp_path, root, "whats-new", "--all")
    assert "Old news" in out and "Handoffs carry their subs" in out
    code, out = gk(tmp_path, root, "whats-new", "--since", "2.1.0", "--attention")
    assert "Guards now fail closed" in out and "Windows jobs" not in out
    code, out = gk(tmp_path, root, "whats-new", "--since", "nope")
    assert code == 2
    code, out = gk(tmp_path, root, "whats-new", "--all", "--json")
    assert len(json.loads(out)["entries"]) == len(NOTES)


# ---- the notes the plugin carries ---------------------------------------------------------------
def test_shipped_notes_are_valid_and_cover_this_version():
    notes = W.load_notes(os_name="all")
    assert notes, "plugins/core/whats-new/ carries no notes"
    raw = 0
    for name in os.listdir(W.notes_dir()):
        with open(os.path.join(W.notes_dir(), name), encoding="utf-8") as fh:
            raw += len(json.load(fh)["entries"])
    assert raw == len(notes), "a shipped note failed the reader's checks"
    version = C.core_version()
    assert any(n["versions"].get("core") == version for n in notes), "no note for core %s" % version
    for n in notes:
        for a in n.get("ask") or []:
            assert a["key"] in C.SCHEMA_BY_KEY


# ---- release_notes.py and the trailer check ------------------------------------------------------
MSG = ("core 9.1.0, interjector 9.2.0: something users notice\n\nBody.\n\nOrigin: maintenance\n"
       "Release-Note: Something users notice now works.\nRelease-Attention: new-refusal\n"
       "Release-Ask: notices.whats_new\nRelease-Ask: delivery.ci windows\n")


def test_parse_message():
    p = RN.parse(MSG)
    assert p["versions"] == {"core": "9.1.0", "interjector": "9.2.0"}
    assert p["note"] == "Something users notice now works." and p["attention"] == "new-refusal"
    assert p["ask"] == [{"key": "notices.whats_new", "os": []}, {"key": "delivery.ci", "os": ["windows"]}]
    assert RN.file_name(p["versions"]) == "core-9.1.0_interjector-9.2.0.json"
    assert RN.parse(MSG + "Release-OS: windows macos\n")["os"] == ["windows", "macos"]
    assert RN.entry(RN.parse(MSG + "Release-OS: windows\n"), "d")["os"] == ["windows"]
    assert RN.parse("core 1.0.0: x\n\nRelease-Note: y\nRelease-OS: beos\n")["problems"]
    bad = RN.parse("core 1.0.0: x\n\nRelease-Note: y\nRelease-Attention: loud\nRelease-Ask: Bad Key\n")
    assert len(bad["problems"]) == 2


def test_add_then_check(tmp_path, monkeypatch):
    monkeypatch.setattr(RN, "ROOT", str(tmp_path))
    msg = tmp_path / "msg.txt"
    msg.write_text(MSG, encoding="utf-8")
    assert RN.main(["add", "--message-file", str(msg), "--date", "2030-01-01"]) == 0
    rel = "plugins/core/whats-new/core-9.1.0_interjector-9.2.0.json"
    text = (tmp_path / rel).read_text(encoding="utf-8")
    assert RN.check(MSG, lambda r: text if r == rel else None) == []
    assert "no release note file" in RN.check(MSG, lambda r: None)[0]
    changed = MSG.replace("now works.", "now works well.")
    assert "does not match" in RN.check(changed, lambda r: text if r == rel else None)[0]
    loaded = W.load_notes(str(tmp_path / "plugins" / "core" / "whats-new"))
    known = [k for k in ("notices.whats_new", "delivery.ci") if k in C.SCHEMA_BY_KEY]
    assert loaded[0]["attention"] == "new-refusal" and [a["key"] for a in loaded[0]["ask"]] == known


def tree(notes=None, core="9.1.0", interjector="9.2.0", desc="x"):
    """A reader of a synthetic commit tree: two plugin.json files and, optionally, the notes file."""
    files = {"plugins/core/.claude-plugin/plugin.json": json.dumps({"version": core, "description": desc}),
             "plugins/interjector/.claude-plugin/plugin.json": json.dumps({"version": interjector})}
    if notes is not None:
        files["plugins/core/whats-new/core-9.1.0_interjector-9.2.0.json"] = notes
    return files.get


OLD = tree(core="9.0.0", interjector="9.1.0")
BUMP = ["plugins/core/.claude-plugin/plugin.json", "plugins/interjector/.claude-plugin/plugin.json",
        "plugins/core/hooks/x.py"]
MANIFEST = TC.load_manifest("plugins/**\n")


def test_trailer_check_requires_the_notes_file_for_a_version_bump():
    assert TC.problems(MSG, BUMP, MANIFEST, tree(), OLD) == ["missing-release-notes-file"]
    text = RN.dumps([RN.entry(RN.parse(MSG), "2030-01-01")])
    assert TC.problems(MSG, BUMP, MANIFEST, tree(text), OLD) == []
    assert TC.problems(MSG, ["plugins/core/hooks/x.py"], MANIFEST, tree(), OLD) == []   # no bump, no file
    assert TC.problems(MSG, BUMP, MANIFEST) == []          # no tree reader: the old check only
    other = RN.dumps([RN.entry(RN.parse(MSG.replace("works.", "runs.")), "")])
    assert TC.problems(MSG, BUMP, MANIFEST, tree(other), OLD) == ["release-notes-mismatch"]


def test_trailer_check_ignores_a_plugin_json_edit_that_keeps_the_version():
    same = tree(core="9.1.0", interjector="9.2.0")
    msg = "Describe the core plugin better\n\nBody.\n\nOrigin: maintenance\nRelease-Note: Wording only.\n"
    assert TC.problems(msg, BUMP[:1], MANIFEST, tree(desc="better"), same) == []


def test_trailer_check_refuses_a_subject_that_names_other_versions():
    text = RN.dumps([RN.entry(RN.parse(MSG), "2030-01-01")])
    wrong_old = tree(core="9.1.0", interjector="9.1.0")      # only interjector moved; the subject names core too
    assert TC.problems(MSG, BUMP, MANIFEST, tree(text), wrong_old) == ["release-notes-version-mismatch"]
    new_files = TC.problems(MSG, BUMP, MANIFEST, tree(text), lambda r: None)   # a new plugin counts as a bump
    assert new_files == []


def test_check_refuses_an_ask_that_is_not_a_setting():
    msg = MSG.replace("Release-Ask: notices.whats_new", "Release-Ask: notices.whats_nwe")
    text = RN.dumps([RN.entry(RN.parse(msg), "")])
    assert any("not a profile setting" in p for p in RN.check(msg, tree(text)))
    assert TC.problems(msg, BUMP, MANIFEST, tree(text), OLD) == ["bad-release-trailer"]


def test_seed_marks_all_match_and_name_settings():
    marks_path = os.path.join(ROOT, "scripts", "release_notes_seed.json")
    if not os.path.exists(marks_path):
        pytest.skip("the seed's hand marks stay in the development repository")
    curated = json.load(open(marks_path, encoding="utf-8"))
    seeded = json.load(open(os.path.join(W.notes_dir(), "history-v0.0.5.json"), encoding="utf-8"))["entries"]
    notes = {e["note"] for e in seeded}
    for key, mark in curated["marks"].items():
        plugin, version = key.split()
        hits = [e for e in seeded if e["versions"].get(plugin) == version and mark["ask"][0] in e.get("ask", [])]
        assert hits, "seed mark %s is not in the shipped notes: run release_notes.py seed again" % key
        for a in mark["ask"]:
            assert a["key"] in C.SCHEMA_BY_KEY, key
    for original, rw in curated["rewrites"].items():
        if not rw.get("maintenance"):
            assert rw["note"] in notes, "rewrite not shipped: %s" % rw["note"][:60]
    assert sum(1 for e in seeded if e.get("maintenance")) == sum(1 for r in curated["rewrites"].values()
                                                                if r.get("maintenance"))


def test_maintenance_notes_are_counted_not_shown(tmp_path):
    notes = NOTES + [note({"core": "2.1.0"}, "Internal tidy-up.", date="2030-01-02")]
    notes[-1]["maintenance"] = True
    make_core(tmp_path, "2.0.0", notes=notes)
    hook(tmp_path, "2.0.0")
    make_core(tmp_path, "2.1.0", notes=notes)
    msg = hook(tmp_path, "2.1.0")["systemMessage"]
    assert "Internal tidy-up" not in msg and "1 maintenance changes" in msg
    code, out = gk(tmp_path, make_core(tmp_path, "2.1.0", notes=notes), "whats-new", "--all")
    assert "Internal tidy-up" in out


def test_a_long_jump_never_hides_attention_items_silently():
    many = [note({"core": "2.%d.0" % i}, "Attention %d." % i, attention="behaviour-change",
                 date="2030-02-%02d" % i) for i in range(1, 13)]
    many += [note({"core": "3.%d.0" % i}, "Plain %d." % i, date="2030-03-%02d" % i) for i in range(1, 6)]
    hint = "gnomonkit whats-new --attention"
    lines, left = W.render(sorted(many, key=lambda e: e["date"], reverse=True), limit=W.MAX_LINES,
                           attention_hint=hint)
    shown = sum("Attention" in l and "more need" not in l for l in lines)
    assert shown == W.ATTENTION_LINES and "  %d more need attention: `%s`" % (12 - shown, hint) in lines
    plain = sum("Plain" in l for l in lines)
    assert plain >= W.MIN_OTHERS and left == 5 - plain
    assert len(lines) <= W.MAX_LINES


def test_attention_items_that_fit_are_all_shown_without_a_pointer():
    few = [note({"core": "2.%d.0" % i}, "Attention %d." % i, attention="new-refusal", date="2030-02-%02d" % i)
           for i in range(1, 5)]
    lines, left = W.render(few, limit=W.MAX_LINES, attention_hint="x")
    assert sum("Attention" in l for l in lines) == 4 and not any("more need" in l for l in lines) and left == 0


def test_the_cap_counts_printed_lines_not_notes():
    long = "A long explanation that goes on and on about what changed for the user. " * 4
    many = [note({"core": "2.%d.0" % i}, long.strip(), date="2030-02-%02d" % i) for i in range(1, 9)]
    lines, left = W.render(many, limit=W.MAX_LINES)
    assert len(lines) <= W.MAX_LINES + 4 and all(len(l) <= W.WRAP for l in lines)   # MIN_OTHERS may overrun a little
    assert left == 8 - sum(l.startswith("  - ") for l in lines) and left > 0


def test_a_note_for_one_os_is_not_shown_or_counted_elsewhere(tmp_path):
    win = note({"core": "2.1.0"}, "Windows only change.", attention="behaviour-change")
    win["os"] = ["windows"]
    both = note({"core": "2.1.0"}, "Change for everyone.")
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "n.json").write_text(json.dumps({"format": 1, "entries": [win, both]}))
    for os_name, expect in (("windows", 2), ("macos", 1), ("linux", 1), ("all", 2)):
        got = W.load_notes(str(folder), os_name=os_name)
        assert len(got) == expect, os_name
    assert [e["note"] for e in W.load_notes(str(folder), os_name="linux")] == ["Change for everyone."]
    assert W.clean_entry(dict(win, os=["plan9", "windows"]))["os"] == ["windows"]


def test_an_ask_for_one_os_is_not_asked_on_the_others():
    entries = [e for e in map(W.clean_entry, NOTES)]
    keys = lambda os_name: [s.key for s in W.pending_asks(entries, os_name)]  # noqa: E731
    assert "queue.hidden_desktop" in keys("windows")
    assert "queue.hidden_desktop" not in keys("linux") and "queue.hidden_desktop" not in keys("macos")
    assert "notices.whats_new" in keys("linux")


def test_the_shipped_hidden_desktop_note_is_windows_only():
    hit = [e for e in W.load_notes(os_name="all") if e["versions"].get("core") == "1.73.0" and e.get("attention")]
    assert hit and all(e.get("os") == ["windows"] for e in hit)
    assert not any(e["versions"].get("core") == "1.73.0" and e.get("attention")
                   for e in W.load_notes(os_name="linux"))


# Every ask the notes make on any OS answered (the Windows-only one too, so the tests hold on every platform).
ANSWERED_ALL = '[notices]\nwhats_new = "all"\n[queue]\nhidden_desktop = "all"\n'


# ---- review round 1: lost questions, unwatched runs, corrupt state, version order -----------------------
def test_an_unanswered_question_is_asked_once_more_then_listed(tmp_path):
    hook(tmp_path, "2.0.0")
    assert "What is new after an update" in hook(tmp_path, "2.3.0")["hookSpecificOutput"]["additionalContext"]
    again = hook(tmp_path, "2.3.0")
    assert again and "systemMessage" not in again
    assert "asked once before" in again["hookSpecificOutput"]["additionalContext"]
    assert hook(tmp_path, "2.3.0") is None                     # twice in all
    code, out = gk(tmp_path, make_core(tmp_path, "2.3.0"), "whats-new")
    assert "still wait for your choice" in out and "notices.whats_new" in out
    (tmp_path / "personal.toml").write_text(ANSWERED_ALL, encoding="utf-8")
    code, out = gk(tmp_path, make_core(tmp_path, "2.3.0"), "whats-new")
    assert "still wait" not in out                              # answered: no longer listed


def test_an_answered_question_is_not_asked_again(tmp_path):
    hook(tmp_path, "2.0.0")
    hook(tmp_path, "2.3.0")
    (tmp_path / "personal.toml").write_text(ANSWERED_ALL.replace('"all"\n[queue]', '"attention"\n[queue]'),
                                            encoding="utf-8")
    assert hook(tmp_path, "2.3.0") is None


@pytest.mark.parametrize("entry", ["sdk-cli", "sdk-py", "sdk-ts"])
def test_non_interactive_runs_neither_show_nor_record(tmp_path, entry):
    hook(tmp_path, "2.0.0")
    assert hook(tmp_path, "2.1.0", CLAUDE_CODE_ENTRYPOINT=entry) is None
    assert seen(tmp_path)["versions"]["core"] == "2.0.0"


def test_a_corrupt_seen_file_counts_as_a_first_run(tmp_path):
    hook(tmp_path, "2.0.0")
    (tmp_path / "gk" / "whats-new" / "seen.json").write_text("{not json", encoding="utf-8")
    assert hook(tmp_path, "2.1.0") is None                     # no snapshots: recorded, nothing replayed
    assert seen(tmp_path)["versions"]["core"] == "2.1.0"


def test_old_snapshots_do_not_count(tmp_path):
    snaps = tmp_path / "gk" / "freshness" / "sessions"
    snaps.mkdir(parents=True)
    old = snaps / "old.json"
    old.write_text(json.dumps({"versions": {"core@" + MARKET: "2.0.0"}}))
    os.utime(old, (1, 1))
    assert hook(tmp_path, "2.2.0") is None


def test_versions_compare_as_numbers_and_never_go_back(tmp_path):
    assert W.vtuple("1.10.0") > W.vtuple("1.9.0")
    assert W.vtuple("1.74.0-rc1") is None
    hook(tmp_path, "2.2.0")
    assert hook(tmp_path, "2.1.0") is None
    assert seen(tmp_path)["versions"]["core"] == "2.2.0"
