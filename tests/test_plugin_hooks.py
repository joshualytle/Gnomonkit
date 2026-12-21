"""Run every plugin's standalone hook test script (plugins/*/hooks/test_*.py) and require a pass.

The hook tests are self-contained scripts that exit non-zero on failure, so they also run on their
own (`python plugins/core/hooks/test_heredoc_guard.py`). This wrapper puts them in the one pytest run.
"""
import glob
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = sorted(glob.glob(os.path.join(ROOT, "plugins", "*", "hooks", "test_*.py")))


@pytest.mark.parametrize("script", SCRIPTS, ids=[os.path.relpath(s, ROOT) for s in SCRIPTS])
def test_hook_script_passes(script):
    r = subprocess.run([sys.executable, script], capture_output=True, text=True, cwd=os.path.dirname(script))
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]


def test_every_marketplace_plugin_has_a_manifest():
    mk = json.load(open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8"))
    for p in mk["plugins"]:
        src = p["source"]
        assert isinstance(src, str) and src.startswith("./"), p["name"]
        manifest = os.path.join(ROOT, src, ".claude-plugin", "plugin.json")
        assert os.path.exists(manifest), "missing " + manifest
        assert json.load(open(manifest, encoding="utf-8"))["name"] == p["name"]


def test_hooks_json_points_at_existing_scripts():
    for hj in glob.glob(os.path.join(ROOT, "plugins", "*", "hooks", "hooks.json")):
        plugin_root = os.path.dirname(os.path.dirname(hj))
        data = json.load(open(hj, encoding="utf-8"))
        for entries in data["hooks"].values():
            for entry in entries:
                for h in entry["hooks"]:
                    cmd = h["command"]
                    path = cmd.split("${CLAUDE_PLUGIN_ROOT}/", 1)[1].split('"')[0]
                    assert os.path.exists(os.path.join(plugin_root, path)), cmd


# How every hook starts Python (plugins/core/README.md, "How the hooks start Python"). Claude Code runs
# the command through `sh -c` on macOS/Linux and Git Bash on Windows. python3 where it exists (many
# Linux/macOS systems have no `python`), but plain python under Git Bash, where python3 is often the
# Microsoft Store stub that is on PATH and doesn't run. Builtins only (no fork), and `exec` means one
# run whose exit code (2 = block) reaches Claude Code: never a `python x || python3 x` re-run.
# LOADER runs the script in place of `python script.py`. Python exits 2 when it can't open its script
# (an application-control tool refusing the plugin folder, say), and exit 2 from PreToolUse blocks
# every call; the loader skips the hook instead (exit 0) and says why once, at session start.
LOADER = """import os,sys,runpy
s=sys.argv[1];sys.argv=sys.argv[1:];sys.path[0]=os.path.dirname(s)
try:open(s,'rb').close()
except OSError as e:
 import json
 try:ev=json.load(sys.stdin).get('hook_event_name')
 except Exception:ev=None
 ev=='SessionStart' and print('Gnomonkit: Python cannot open %s (%s), so this hook is skipped. Allow the plugin cache folder in your application control.'%(s,e))
 sys.exit(0)
runpy.run_path(s,run_name='__main__')"""
NO_PYTHON = ("Gnomonkit: Python 3 was not found (as python3 or python), so its hooks are off and none of its "
             "checks run. Install Python 3, make sure it is on the PATH, then restart Claude Code.")
HOOK_PY = ('case "$OSTYPE" in msys*|cygwin*) py=python;; *) command -v python3 >/dev/null 2>&1 '
           '&& py=python3 || py=python;; esac; command -v "$py" >/dev/null 2>&1 || { echo \'' + NO_PYTHON
           + '\' >&2; exit 1; }; exec "$py" -c "' + LOADER + '" ')


def _hook_commands():
    for hj in sorted(glob.glob(os.path.join(ROOT, "plugins", "*", "hooks", "hooks.json"))):
        data = json.load(open(hj, encoding="utf-8"))
        for entries in data["hooks"].values():
            for entry in entries:
                for h in entry["hooks"]:
                    yield os.path.relpath(hj, ROOT), h


def test_every_hook_command_starts_python_portably():
    """A bare `python` exits 127 on python3-only systems and Claude Code carries on without the hook."""
    seen = 0
    for where, h in _hook_commands():
        seen += 1
        assert h.get("type") == "command", where
        assert "args" not in h and "shell" not in h, "%s: shell form, default shell: %r" % (where, h)
        cmd = h["command"]
        assert re.fullmatch(re.escape(HOOK_PY) + r'"\$\{CLAUDE_PLUGIN_ROOT\}/hooks/[A-Za-z0-9_]+\.py"', cmd), \
            "%s: hook command must be the portable form (HOOK_PY + the quoted script): %s" % (where, cmd)
    assert seen >= 10  # a floor against scanning nothing; core now runs a dispatcher per event
    with open(os.path.join(ROOT, "plugins", "core", "README.md"), encoding="utf-8") as f:
        assert LOADER in f.read(), "plugins/core/README.md must show the loader the hooks run"


def _sh_path(p):
    """A directory as it goes in sh's colon-separated PATH (C:/x -> /c/x under Git Bash)."""
    s = p.as_posix()
    return "/" + s[0].lower() + s[2:] if sys.platform == "win32" and s[1:2] == ":" else s


def _sh_run(sh, cmd, env):
    if sys.platform == "win32":
        env = dict(env, SYSTEMROOT=os.environ.get("SYSTEMROOT", ""))
    return subprocess.run([sh, "-c", cmd], env=env, capture_output=True, text=True)


def test_portable_hook_form_picks_one_interpreter_and_keeps_exit_code(tmp_path):
    """Run HOOK_PY through the real sh with fake interpreters: the right one runs once, exit 2 survives."""
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("no sh on PATH")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "h.py").write_text("", encoding="utf-8")
    cmd = HOOK_PY + '"${CLAUDE_PLUGIN_ROOT}/hooks/h.py"'
    # bash sets OSTYPE itself (Git Bash: msys/cygwin, macOS: darwin); dash and friends read it from the
    # environment, so there every platform's branch can be exercised.
    probe = _sh_run(sh, 'printf %s "$OSTYPE"', {"PATH": "/usr/bin:/bin", "OSTYPE": "probe"}).stdout
    ostypes = ["linux-gnu", "msys", "cygwin"] if probe == "probe" else [probe]
    n = 0
    for ostype in ostypes:
        windows = ostype.startswith(("msys", "cygwin"))
        for have in (("python3",), ("python",), ("python", "python3")):
            want = "python" if windows or have == ("python",) else "python3"
            if windows and "python" not in have:
                continue  # Git Bash never tries python3: the Store stub would pass `command -v`
            n += 1
            bin_dir = tmp_path / ("bin%d" % n)
            bin_dir.mkdir()
            log = bin_dir / "ran.log"
            for name in have:
                exe = bin_dir / name
                exe.write_text('#!/bin/sh\necho %s >> "%s"\nexit 2\n' % (name, log.as_posix()),
                               encoding="utf-8", newline="\n")
                exe.chmod(0o755)
            # Only the fakes on PATH: a real python3 in /usr/bin (as on CI runners) would otherwise win.
            env = {"PATH": _sh_path(bin_dir), "CLAUDE_PLUGIN_ROOT": tmp_path.as_posix(),
                   "OSTYPE": ostype}
            r = _sh_run(sh, cmd, env)
            assert r.returncode == 2, (have, ostype, r.returncode, r.stderr)
            assert log.read_text().split() == [want], (have, ostype, log.read_text())
    assert n >= 2


def test_no_python_says_so_and_never_blocks(tmp_path):
    """With neither python3 nor python on PATH the hook writes the plain reason to stderr and exits 1: a
    non-blocking hook error Claude Code shows the user on every event, instead of a bare exit 127 whose
    'command not found' says nothing about what to do. Never 2, which would block the tool call."""
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("no sh on PATH")
    empty = tmp_path / "empty"
    empty.mkdir()
    cmd = HOOK_PY + '"${CLAUDE_PLUGIN_ROOT}/hooks/h.py"'
    for ostype in ("linux-gnu", "msys"):
        r = _sh_run(sh, cmd, {"PATH": _sh_path(empty), "CLAUDE_PLUGIN_ROOT": tmp_path.as_posix(), "OSTYPE": ostype})
        assert r.returncode == 1, (ostype, r.returncode, r.stderr)
        assert r.stderr.strip() == NO_PYTHON and r.stdout == "", (ostype, r.stdout, r.stderr)


def _run_loader(script, event="PreToolUse"):
    return subprocess.run([sys.executable, "-c", LOADER, str(script), "arg"], capture_output=True, text=True,
                          input=json.dumps({"hook_event_name": event}))


def test_loader_runs_the_script_as_python_would(tmp_path):
    """Same argv, __file__, sys.path[0] and stdin as `python script.py`, and a deliberate exit 2 still blocks."""
    s = tmp_path / "h.py"
    s.write_text("import json, os, sys\n"
                 "print(json.dumps([sys.argv, __file__, sys.path[0], __name__, json.load(sys.stdin)]))\n"
                 "sys.exit(2)\n", encoding="utf-8")
    r = _run_loader(s)
    assert r.returncode == 2, r.stderr
    argv, file, path0, name, payload = json.loads(r.stdout)
    assert argv == [str(s), "arg"] and file == str(s) and name == "__main__"
    assert os.path.samefile(path0, tmp_path) and payload == {"hook_event_name": "PreToolUse"}


def test_loader_skips_a_script_python_cannot_open(tmp_path):
    """Plain `python missing.py` exits 2, which blocks every tool call; the loader exits 0 instead."""
    missing = tmp_path / "gone.py"
    assert subprocess.run([sys.executable, str(missing)], capture_output=True).returncode == 2
    r = _run_loader(missing)
    assert (r.returncode, r.stdout) == (0, ""), (r.returncode, r.stdout, r.stderr)
    r = _run_loader(missing, "SessionStart")  # said once, where the session shows it
    assert r.returncode == 0 and "cannot open" in r.stdout and str(missing) in r.stdout, r.stdout


def test_hook_command_runs_a_real_hook_end_to_end(tmp_path):
    """The exact hooks.json form through the real sh and this Python: a block reaches Claude Code as 2."""
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("no sh on PATH")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "h.py").write_text("import sys\nsys.exit(2)\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("python", "python3"):
        exe = bin_dir / name
        exe.write_text('#!/bin/sh\nexec "%s" "$@"\n' % _sh_path(pathlib.Path(sys.executable)), encoding="utf-8", newline="\n")
        exe.chmod(0o755)
    env = {"PATH": _sh_path(bin_dir) + ":/usr/bin:/bin", "CLAUDE_PLUGIN_ROOT": tmp_path.as_posix()}
    assert _sh_run(sh, HOOK_PY + '"${CLAUDE_PLUGIN_ROOT}/hooks/h.py"', env).returncode == 2
    r = _sh_run(sh, HOOK_PY + '"${CLAUDE_PLUGIN_ROOT}/hooks/gone.py"', env)
    assert r.returncode == 0, (r.returncode, r.stderr)


def test_router_rules_point_at_shipped_skills():
    """A trigger for a skill that isn't in the plugin would suggest something that can't load."""
    for tj in glob.glob(os.path.join(ROOT, "plugins", "*", "hooks", "triggers.json")):
        plugin_root = os.path.dirname(os.path.dirname(tj))
        skills = set(os.listdir(os.path.join(plugin_root, "skills")))
        for rule in json.load(open(tj, encoding="utf-8"))["triggers"]:
            assert rule["skill"] in skills, rule["skill"]


def test_triggers_json_matches_yaml():
    """triggers.json is the runtime copy (no PyYAML needed); it must be regenerated from the YAML."""
    pytest.importorskip("yaml")
    builders = glob.glob(os.path.join(ROOT, "plugins", "*", "hooks", "build_triggers_json.py")) + \
        glob.glob(os.path.join(ROOT, "plugins", "*", "hooks", "build_skill_map_json.py"))
    for b in builders:
        r = subprocess.run([sys.executable, b, "--check"], capture_output=True, text=True, cwd=os.path.dirname(b))
        assert r.returncode == 0, r.stdout + r.stderr


def test_plugin_version_bumped_with_hook_or_skill_changes():
    """Installs only update when plugin.json's version changes. Guard against a hook or skill
    landing while the manifest still carries a version an earlier commit already shipped."""
    for manifest in glob.glob(os.path.join(ROOT, "plugins", "*", ".claude-plugin", "plugin.json")):
        plugin_dir = os.path.dirname(os.path.dirname(manifest))
        rel = os.path.relpath(plugin_dir, ROOT).replace("\\", "/")
        version = json.load(open(manifest, encoding="utf-8"))["version"]
        # The commit that last touched the plugin's hooks or skills...
        last_change = subprocess.run(
            ["git", "log", "-1", "--format=%H", "--", rel + "/hooks", rel + "/skills"],
            capture_output=True, text=True, cwd=ROOT).stdout.strip()
        if not last_change:
            continue
        # ...must not predate the commit that set the current version.
        set_version = subprocess.run(
            ["git", "log", "-1", "--format=%H", "-S", '"version": "%s"' % version, "--",
             rel + "/.claude-plugin/plugin.json"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
        if not set_version:
            continue  # version not committed yet (working tree); nothing to compare
        newer = subprocess.run(["git", "merge-base", "--is-ancestor", last_change, set_version],
                               cwd=ROOT).returncode == 0
        assert newer, "%s: hooks/skills changed after version %s was set; bump it" % (rel, version)


def _load(name):
    """Import plugins/core/hooks/<name>.py fresh, so module-level env reads see the test's env."""
    import importlib.util
    path = os.path.join(ROOT, "plugins", "core", "hooks", name + ".py")
    spec = importlib.util.spec_from_file_location("core_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_router_state_file_is_per_plugin():
    """An overlay ships its own copy of the router; both fire at once, so they must not share a file."""
    assert _load("skill_router")._plugin_name() == "core"


def test_router_state_dir_env_override(tmp_path, monkeypatch):
    """A benchmark run must keep router state inside its sandbox, not in the home directory."""
    monkeypatch.setenv("GNOMONKIT_ROUTER_STATE_DIR", str(tmp_path / "rs"))
    assert _load("skill_router").STATE_DIR == str(tmp_path / "rs")


@pytest.mark.parametrize("plugin", ["core", "supply-chain"])
def test_router_asks_for_the_load_and_never_approves_the_call(plugin, tmp_path):
    """A suggestion names plugin:skill and the Skill tool, and sends no permissionDecision: "allow"
    there would skip the user's permission prompt for every call the router matched."""
    hooks = os.path.join(ROOT, "plugins", plugin, "hooks")
    sys.path.insert(0, hooks)
    try:
        spec = importlib.util.spec_from_file_location(plugin + "_router_rules", os.path.join(hooks, "skill_router.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rule = next(r for r in mod.load_rules() if r.get("command_patterns") and (r.get("fixtures") or {}).get("fire"))
    finally:
        sys.path.remove(hooks)
    tool = "Bash" if "Bash" in (rule.get("tools") or ["Bash"]) else rule["tools"][0]
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": "routertest",
               "tool_input": {"command": rule["fixtures"]["fire"][0]},
               "cwd": (rule.get("repos") or ["anyrepo"])[0]}
    env = dict(os.environ, GNOMONKIT_ROUTER_STATE_DIR=str(tmp_path))
    out = subprocess.run([sys.executable, os.path.join(hooks, "skill_router.py")], input=json.dumps(payload),
                         capture_output=True, text=True, env=env).stdout
    hso = json.loads(out)["hookSpecificOutput"]
    assert "permissionDecision" not in hso
    assert "skill: %s:%s" % (plugin, rule["skill"]) in hso["additionalContext"]
    # #965: the one-line rule, without a load order or the trigger quote
    assert "Skill tool" not in hso["additionalContext"]
    assert "stated trigger" not in hso["additionalContext"]
    assert " ".join(rule["say"].split()) in hso["additionalContext"]


def _router_fire(plugin, tmp_path, overrides, sub=""):
    """Run `plugin`'s router on a firing fixture inside a synthetic project; return (rule, context or "")."""
    hooks = os.path.join(ROOT, "plugins", plugin, "hooks")
    sys.path.insert(0, hooks)
    try:
        spec = importlib.util.spec_from_file_location(plugin + "_router_ov", os.path.join(hooks, "skill_router.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rule = next(r for r in mod.load_rules()
                    if r.get("command_patterns") and not r.get("repos")
                    and isinstance(((r.get("fixtures") or {}).get("fire") or [None])[0], str))
    finally:
        sys.path.remove(hooks)
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    if overrides is not None:
        (project / ".claude").mkdir()
        (project / ".claude" / "gnomonkit-skills.json").write_text(
            json.dumps({"skills": overrides(plugin, rule["skill"])}), encoding="utf-8")
    cwd = project / sub if sub else project
    cwd.mkdir(parents=True, exist_ok=True)
    tool = "Bash" if "Bash" in (rule.get("tools") or ["Bash"]) else rule["tools"][0]
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "session_id": "ovtest",
               "tool_input": {"command": rule["fixtures"]["fire"][0]}, "cwd": str(cwd)}
    env = dict(os.environ, GNOMONKIT_ROUTER_STATE_DIR=str(tmp_path / "state"))
    out = subprocess.run([sys.executable, os.path.join(hooks, "skill_router.py")], input=json.dumps(payload),
                         capture_output=True, text=True, env=env).stdout
    return rule, (json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else "")


@pytest.mark.parametrize("plugin", ["core", "supply-chain"])
def test_router_skips_a_skill_the_project_turned_off(plugin, tmp_path):
    """A project's .claude/gnomonkit-skills.json can turn a central skill off, by bare or qualified name."""
    rule, ctx = _router_fire(plugin, tmp_path, None)
    assert "skill: %s:%s" % (plugin, rule["skill"]) in ctx  # baseline: it fires with no project file
    for i, key in enumerate(["%s", plugin + ":%s"]):
        _, ctx = _router_fire(plugin, tmp_path / str(i), lambda p, s, key=key: {key % s: "off"}, sub="src/deep")
        assert ctx == "", ctx


@pytest.mark.parametrize("plugin", ["core", "supply-chain"])
def test_router_points_at_the_project_override_instead(plugin, tmp_path):
    """"see <path>" replaces the load ask with the project's own guidance."""
    rule, ctx = _router_fire(plugin, tmp_path, lambda p, s: {p + ":" + s: "see docs/OUR-RULES.md"})
    assert "see docs/OUR-RULES.md" in ctx
    assert "%s:%s" % (plugin, rule["skill"]) in ctx
    assert "load this skill" not in ctx.lower()


def test_router_ignores_a_broken_override_file(tmp_path):
    """A malformed project file must not silence the router or break the call."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gnomonkit-skills.json").write_text("{not json", encoding="utf-8")
    assert _load("skill_router").project_overrides(str(tmp_path)) == {}


def _core_router(tmp_path, command, project_json, sub="src"):
    """Run the core router on `command` in a synthetic project holding `project_json`; return its context."""
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    if project_json is not None:
        (project / ".claude").mkdir()
        (project / ".claude" / "gnomonkit-skills.json").write_text(json.dumps(project_json), encoding="utf-8")
    cwd = project / sub
    cwd.mkdir(parents=True, exist_ok=True)
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "tooltest",
               "tool_input": {"command": command}, "cwd": str(cwd)}
    env = dict(os.environ, GNOMONKIT_ROUTER_STATE_DIR=str(tmp_path / "state"))
    out = subprocess.run([sys.executable, os.path.join(ROOT, "plugins", "core", "hooks", "skill_router.py")],
                         input=json.dumps(payload), capture_output=True, text=True, env=env).stdout
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


TOOLING = {"tooling": {"pull_requests": "run `make pr` (it applies the branch rules)",
                       "commits": "type(scope): subject, no Conventional Commits footer",
                       "worktrees": "`tool wt new <task>` (it copies the local credentials file)",
                       "work_items": "an external tracker; see docs/TRACKER.md"}}


def test_router_carries_the_projects_declared_pr_and_commit_tooling(tmp_path):
    """ship-through-prs names `gh` and Conventional Commits; a project that declares its own PR command and
    commit convention gets those on the suggestion, and only the entries that bear on that skill."""
    ctx = _core_router(tmp_path, "git push origin main", TOOLING)
    assert "skill: core:ship-through-prs" in ctx
    assert "declares its own tooling" in ctx
    assert "pull_requests: run `make pr`" in ctx and "commits: type(scope): subject" in ctx
    assert "worktrees:" not in ctx and "work_items:" not in ctx


def test_router_carries_the_projects_declared_worktree_command(tmp_path):
    """folder-placement prescribes where worktrees go; a project's declared worktree command rides on it."""
    ctx = _core_router(tmp_path, "git worktree add ../app-feat -b feat/x", TOOLING)
    assert "skill: core:folder-placement" in ctx
    assert "worktrees: `tool wt new <task>`" in ctx
    assert "pull_requests:" not in ctx


def test_router_without_declared_tooling_is_unchanged(tmp_path):
    ctx = _core_router(tmp_path, "git push origin main", {"skills": {}})
    assert "skill: core:ship-through-prs" in ctx and "declares its own tooling" not in ctx


def test_a_mixed_team_declaration_rides_on_central_rules_sync():
    """central-rules-sync says to replace a local rule with a pointer; in a repo where some contributors
    run without the plugin that deletes the rule for them, so a declared `contributors` entry rides on it."""
    mod = _load("skill_router")
    tooling = mod.project_tooling("", {"tooling": {"contributors": "mixed: local rules stay authoritative",
                                                   "commits": "type(scope): subject"}})
    assert mod.tooling_for(tooling, "core:central-rules-sync") == [
        "contributors: mixed: local rules stay authoritative"]
    assert mod.tooling_for(tooling, "core:claude-project-format") == [
        "contributors: mixed: local rules stay authoritative"]
    assert mod.tooling_for(tooling, "core:ship-through-prs") == ["commits: type(scope): subject"]
    with open(os.path.join(ROOT, "plugins", "core", "skills", "central-rules-sync", "SKILL.md"),
              encoding="utf-8") as fh:
        skill = fh.read()
    assert "When not every contributor loads the plugin" in skill and '"contributors"' in skill


def test_project_tooling_keeps_only_one_line_text():
    """Values that are not text, empty, or carry control characters are left out; long ones are cut."""
    mod = _load("skill_router")
    data = {"tooling": {"Commits": "  short  ", "tests": 3, "ci": "", "pull_requests": "a\nb",
                        "memory": "m" * 400}}
    assert mod.project_tooling("", data) == {"commits": "short", "memory": "m" * 300}
    assert mod.project_tooling("", {"tooling": ["not", "a", "table"]}) == {}


def test_interlock_memory_glob_empty_reads_nothing(monkeypatch):
    """With the glob emptied, the interlock must not read the user's memory files at all."""
    monkeypatch.setenv("GNOMONKIT_MEMORY_GLOB", "")
    assert _load("destructive_interlock").search_memory("delete the exports directory with rm") == []


def test_every_skill_has_a_description():
    for sk in glob.glob(os.path.join(ROOT, "plugins", "*", "skills", "*", "SKILL.md")):
        head = open(sk, encoding="utf-8").read(2000)
        assert head.startswith("---") and "\ndescription:" in head, sk
        # Claude Code falls back to the folder name; plugin directories and scanners want it stated.
        assert "\nname: %s\n" % os.path.basename(os.path.dirname(sk)) in head.replace("\r\n", "\n"), sk


def test_every_plugin_ships_its_licence_and_security_policy():
    """An install copies the plugin folder alone, so each carries the repo's LICENSE and a SECURITY.md."""
    licence = open(os.path.join(ROOT, "LICENSE"), "rb").read()
    policy = open(os.path.join(ROOT, "plugins", "core", "SECURITY.md"), "rb").read()  # one text, copied
    for p in glob.glob(os.path.join(ROOT, "plugins", "*", ".claude-plugin")):
        plugin = os.path.dirname(p)
        assert open(os.path.join(plugin, "LICENSE"), "rb").read() == licence, plugin
        assert open(os.path.join(plugin, "SECURITY.md"), "rb").read() == policy, plugin
