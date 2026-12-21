"""Refusal texts name routes that exist (#538).

A refusal says what was refused and why, and names a route the reader can take: the board action where there
is one, otherwise the orchestrator, and for a step only the owner can take, the agent files it with
`dispatch.py needs-owner`. A terminal command is never the only route, and no text names a page or command that
does not exist. One test per text checks the wording; the sweep fails when any refusal text in the plugins
holds a terminal-only phrase with no other route.

Synthetic data only.
"""
import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
CORE = PLUGINS / "core"
HOOKS = CORE / "hooks"
for p in (str(CORE), str(HOOKS), str(PLUGINS / "interjector"), str(PLUGINS / "interjector" / "skills" / "session-dispatch")):
    if p not in sys.path:
        sys.path.insert(0, p)

# A route other than a terminal: the board, the orchestrator, an owner step filed by the agent.
# Whole words and real route phrases only: "keyboard" and "board_token" are not the board.
ROUTE = re.compile(
    r"\b(?:on|to|from|in) the board\b|\bthe board\b(?! server| token)|\bboard form\b|\bSwitches: "
    r"|\bneeds-owner\b|\borchestrator\b|`say`|\bowner queue\b", re.I)
# A terminal-only route: the user is sent to a terminal.
TERMINAL = re.compile(
    r"\b(?:in|at|from|on)\s+(?:a|an|your|your own|the)\s+(?:plain\s+|normal\s+|real\s+|integrated\s+|administrator\s+)?terminal\b"
    r"|terminal\s+only|only\s+in\s+a\s+terminal|open\s+a\s+terminal", re.I)
# A string that refuses something.
REFUSAL = re.compile(
    r"\brefus(?:e|es|ed|ing|al)\b|\bblock(?:s|ed|ing)?\b|\bden(?:y|ies|ied|ying)\b|\bnot allowed\b|\bmay not\b"
    r"|\bnothing was (?:changed|started|stopped|read)\b|\bcannot\b|\bcan't\b|\bcan not\b", re.I)

# Texts that mention a terminal but are not a refusal sent to an agent, or that are the route's own body:
# (file, a fragment of the text) -> why.
NOT_A_REFUSAL = {
    ('plugins/core/gnomonkit_cmds/_common.py',
     ('refused: %s is running from an Administrator terminal. What it writes would be owned by '
      'Administrators, and your normal sessions could not read it. Run it again from a normal (not '
      'elevated) terminal; nothing was changed.')):
        'an environment fault, not a refusal of a route',
    ('plugins/core/gnomonkit_cmds/blocks.py',
     'setup keep, loosen or turn off each block that has a switch (at a terminal)'):
        "the help line of the owner's wizard, not a refusal",
    ('plugins/core/gnomonkit_cmds/grants.py',
     ("== Orchestration grants: Gnomonkit's check, on top of Claude Code == Plain Claude Code lets a "
      'session start, message or stop any other session. Gnomonkit adds a check: when an agent (not '
      'you) asks to start a session, hand off to a fresh one, message one or stop one, the check looks '
      "at where the asking session's project is and where the other session's project is, and refuses "
      "unless a grant here allows it. A refusal always says it comes from Gnomonkit's grants check. "
      'spawn start a session in a project handoff start a fresh session seeded with a handoff message '
      'comment on, block or hold a session stop stop a session The default Gnomonkit offers, and uses '
      'until you choose (when it knows your projects folder): from <projects folder>/** to <projects '
      'folder>/** all four actions any session in any project under your projects folder, at any depth '
      '(group folders and projects you add later included), may act in any other project there; nothing'
      ' outside it. Stricter choices: a session acts only in its own project; only some of the four '
      'actions; some projects off limits; or nothing at all (every request from a session refused). Run'
      ' by you in a plain terminal, nothing is checked. An agent may not change grants: the guard hook '
      'blocks it and these commands need your terminal.')):
        ("the intro the grants wizard shows the person answering it; the wizard's refusal to an agent "
         'names the board'),
    ('plugins/core/gnomonkit_cmds/grants.py',
     ('Claude Code can refuse these itself: an edit to the grants file, and a session command typed '
      'straight into a shell (session-dispatch runs those after checking the grants). Add these lines '
      'to permissions.deny in your user settings (~/.claude/settings.json), or with /permissions in a '
      'terminal session. Gnomonkit never edits settings files for you:')):
        ("the owner's own set-up advice for permission deny rules in their settings; no agent reads it as "
         'a refusal'),
    ('plugins/core/gnomonkit_cmds/mcp.py',
     ("the launcher %s can't be read, so the relay and login task that run it fail to connect (it was "
      'probably written from an Administrator terminal). To repair it, open an Administrator terminal '
      'and run these two lines; they give the folder back to your account and do nothing else: takeown '
      '/F "%s" /R (makes you the owner of the folder and its files) icacls "%s" /grant "%%USERNAME%%:F"'
      ' /T (gives your account full access to them) Or delete the folder and run `%s` again from a '
      'normal terminal. install-launcher gnomonkit_launch.py')):
        'a Windows repair message for the owner at the machine',
    ('plugins/core/gnomonkit_cmds/mcp.py',
     ("schtasks said: %s The existing task '%s' was registered from an Administrator terminal, so your "
      "normal account can't change it. Windows asks for administrator rights once to delete it%s.  ; "
      'the new task is then registered as your own account')):
        'a Windows repair message for the owner at the machine',
    ('plugins/core/gnomonkit_cmds/mcp.py',
     ('The old task was not deleted (%s). Nothing was changed. To do it by hand: open PowerShell as '
      'administrator, run schtasks /Delete /F /TN "%s" then run this command again from a normal '
      'terminal. schtasks exited %d')):
        'a Windows repair message for the owner at the machine',
    ('plugins/core/gnomonkit_cmds/setup.py',
     ('For {project}, from VS Code first. `{prog} vscode tasks --write --project "{project}"` adds '
      'tasks that run these in the integrated terminal (Terminal > Run Task), so the same guards apply:'
      ' 1. Task "Gnomonkit: allow this project\'s sessions (grants add)" 2. Task "Gnomonkit: trust my '
      'folders (trust sync)", or open the folder in VS Code and accept its trust prompt Or, in a '
      'terminal (an agent may not run these for you): 1. Let its sessions start, hand off to and stop '
      'sessions of this same project: {prog} grants add --from "{project}" --to "{project}" --actions '
      'spawn,handoff,stop 2. Trust the folder, so `claude --bg` accepts it: run `claude` once in '
      '{project} and accept the trust prompt; or, when it sits under a root you set to `trusted` in '
      '`{prog} setup security`: {prog} trust sync')):
        "the owner's VS Code route, not a refusal",
    ('plugins/core/hooks/context_watch.py',
     ('The hand-off to a fresh session did not happen: . . Two ways to continue: (1) type /clear, then '
      'one line: Read and continue from it. (2) from a terminal: the hand-off command was refused: '
      'reason no reason given no new session has started prompts after the hand-off was asked for (a '
      'primary waiting for its subs to report may still hand off once they have) file  The handoff '
      'file: No handoff file was named; ask Claude to write one and say where it is <the handoff file> '
      '<the project folder> " " " " handoff " " --file " " --retire')):
        ('the note shown to the user when a hand-off did not happen: it gives two ways to continue (type '
         '/clear in the chat, or the command), so the terminal is not the only route'),
    ('plugins/core/hooks/gk_grants.py',
     ("problem this process's parents don't lead back to an interactive terminal or desktop (a parent "
      "is gone, a start time can't be read, or the chain ends at a service or scheduler), so it is not "
      'taken as the owner at a terminal')):
        'why a process is not taken as the owner, a reason code',
    ('plugins/interjector/hooks/gk_grants.py',
     ("problem this process's parents don't lead back to an interactive terminal or desktop (a parent "
      "is gone, a start time can't be read, or the chain ends at a service or scheduler), so it is not "
      'taken as the owner at a terminal')):
        'why a process is not taken as the owner, a reason code',
}


def _doc_ids(tree):
    skip = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
            b = n.body[0]
            if isinstance(b, ast.Expr) and isinstance(getattr(b, "value", None), ast.Constant):
                skip.add(id(b.value))
    return skip


def _shown(n, skip):
    """The nodes under `n` whose literals can reach the reader. A condition (the test of a conditional
    expression, a comparison, a comprehension's `if`) probes the code's own state: a route word there is not a
    route the text shows, so its literals are left out (#589)."""
    if id(n) in skip:
        return
    yield n
    if isinstance(n, ast.Compare):
        return
    if isinstance(n, ast.IfExp):
        kids = [n.body, n.orelse]
    elif isinstance(n, ast.comprehension):
        kids = [n.target, n.iter]
    else:
        kids = list(ast.iter_child_nodes(n))
    for c in kids:
        yield from _shown(c, skip)


def _literal(n, skip):
    """The literal text under node `n` in source order (f-strings keep their literal parts), as one string."""
    parts = []
    for c in _shown(n, skip):
        if isinstance(c, ast.Constant) and isinstance(c.value, str):
            parts.append((c.lineno, c.col_offset, c.value))
    parts.sort()
    return " ".join(" ".join(v.split()) for _l, _c, v in parts)


def _units(n, skip):
    """(line, text) units of one statement. A refusal is often written as several constants joined by `+`, `%`,
    implicit concatenation or a list of lines, so the unit is the joined text of the whole expression; only a
    dict (a table of entries) is split, one unit per value, so unrelated entries do not vouch for each other."""
    has_dict = any(isinstance(c, ast.Dict) for c in ast.walk(n))
    if not has_dict:
        text = _literal(n, skip)
        if text:
            yield getattr(n, "lineno", 0), text
        return
    if isinstance(n, ast.Dict):
        for v in n.values:
            yield from _units(v, skip)
        return
    for c in ast.iter_child_nodes(n):
        yield from _units(c, skip)


def _strings(path: Path):
    """(line, text) of the joined literal text of every simple statement in `path` (docstrings left out)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    skip = _doc_ids(tree)
    for scope in ast.walk(tree):
        if isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from _scope_units(_scope_stmts(scope), skip)


def _scope_stmts(scope):
    """The simple statements of one scope, compound statements entered, nested scopes left to their own pass."""
    out, todo = [], list(scope.body)
    while todo:
        n = todo.pop(0)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        kids = []
        for f in ("body", "handlers", "orelse", "finalbody"):
            kids += getattr(n, f, None) or []
        if kids:
            todo = kids + todo
        else:
            out.append(n)
    return out


def _assigned_names(n):
    """The plain names a statement assigns, and whether it extends one (`+=`)."""
    if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
        return [n.target.id], True
    if isinstance(n, ast.Assign):
        return [t.id for t in n.targets if isinstance(t, ast.Name)], False
    if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
        return [n.target.id], False
    return [], False


def _is_build(n):
    """A statement that builds a text from names: `.format(...)`, `%`, `+` or an f-string."""
    for c in ast.walk(n):
        if isinstance(c, ast.JoinedStr) or (isinstance(c, ast.BinOp) and isinstance(c.op, (ast.Mod, ast.Add))):
            return True
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "format":
            return True
    return False


def _loads(n):
    """The names a statement reads as text. The receiver of a method such as `out.append(...)` is the place the
    text goes to, not text the statement builds on, so it is left out; the receiver of `.format` is the template."""
    receivers = {id(c.func.value) for c in ast.walk(n)
                 if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr != "format"}
    return {c.id for c in ast.walk(n)
            if isinstance(c, ast.Name) and isinstance(c.ctx, ast.Load) and id(c) not in receivers}


def _scope_units(stmts, skip):
    """(line, text) units of one scope. A refusal built over several statements (`+=` on a variable, a
    `.format(...)` or `%` that fills a template held in a variable) is read as one text: the pieces a name holds
    join the statement that builds on them, and a name that is extended or built on has no unit of its own,
    since a piece alone would be judged without the rest of its text (#589)."""
    info = []
    for n in stmts:
        names, aug = _assigned_names(n)
        has_dict = any(isinstance(c, ast.Dict) for c in ast.walk(n))
        info.append((n, names, aug, has_dict, _literal(n, skip) if not has_dict else ""))
    holds = {}
    for i, (n, names, aug, has_dict, text) in enumerate(info):
        if not has_dict:
            for nm in names:
                holds.setdefault(nm, []).append(i)
    extended = {nm for n, names, aug, _d, _t in info if aug for nm in names}
    extended |= {nm for n, names, _a, has_dict, _t in info
                 if _is_build(n) and not has_dict for nm in names if nm in _loads(n)}  # `m = m + "..."`
    built_on = set()
    for n, names, aug, has_dict, text in info:
        if _is_build(n) and not has_dict:
            built_on |= _loads(n) & set(holds)

    def held(name, seen, depth=3):
        """The literal text the statements assigning `name` hold, and what they build on, in source order."""
        if name in seen or depth < 0:
            return []
        seen.add(name)
        out = []
        for i in holds.get(name, []):
            n, _nm, _a, _d, text = info[i]
            if text:
                out.append((n.lineno, text))
            if _is_build(n):
                for other in sorted(_loads(n) & set(holds)):
                    out += held(other, seen, depth - 1)
        return out

    for i, (n, names, aug, has_dict, text) in enumerate(info):
        if has_dict:
            yield from _units(n, skip)
            continue
        mine = [nm for nm in names if nm in extended or nm in built_on]
        if mine and text:
            continue  # its text is carried by the statement or the chain that completes it
        if _is_build(n):
            seen, pieces = set(), []
            for nm in sorted(_loads(n) & set(holds)):
                pieces += held(nm, seen)
            if pieces:
                joined = " ".join(t for _l, t in sorted(pieces))
                yield n.lineno, (text + " " + joined).strip()
                continue
        if text:
            yield n.lineno, text
    for nm in sorted(extended):
        seen = set()
        pieces = held(nm, seen)
        if pieces:
            yield min(l for l, _t in pieces), " ".join(t for _l, t in sorted(pieces))


def _plugin_files():
    for p in sorted(PLUGINS.rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if "/test_" in rel or p.name.startswith("test_") or p.name == "live_test.py" or "/tests/" in rel:
            continue
        yield p, rel


def _allowed(rel: str, text: str) -> bool:
    """An allowlist entry is a whole text (as the sweep joins it), never a fragment that a later text could contain."""
    return (rel, text) in NOT_A_REFUSAL


def _findings(path: Path, rel: str):
    """Texts in `path` that refuse something, send the reader to a terminal and name no other route."""
    out, seen = [], 0
    for line, text in _strings(path):
        seen += 1
        if not TERMINAL.search(text) or not REFUSAL.search(text) or ROUTE.search(text):
            continue
        if _allowed(rel, text):
            continue
        out.append("%s:%d: %s" % (rel, line, text[:200]))
    return out, seen


def test_sweep_no_refusal_sends_the_reader_only_to_a_terminal():
    bad, seen = [], 0
    for path, rel in _plugin_files():
        found, n = _findings(path, rel)
        bad += found
        seen += n
    assert seen > 1500, "the sweep read only %d texts: it is not scanning the plugins" % seen
    assert not bad, "refusal texts whose only route is a terminal:\n" + "\n".join(bad)


def test_allowlist_holds_whole_texts_that_still_exist():
    """Every entry is a whole text with a reason, and still matches a text the sweep reads (a stale entry would
    excuse a later text built from the same words)."""
    live = set()
    for path, rel in _plugin_files():
        for _line, text in _strings(path):
            live.add((rel, text))
    for (rel, text), why in NOT_A_REFUSAL.items():
        assert why.strip(), (rel, text[:60])
        assert (rel, text) in live, "stale allowlist entry (or a fragment, not the whole text): %s %r" % (rel, text[:80])
        assert TERMINAL.search(text) and not ROUTE.search(text), "entry needs no allowing: %s %r" % (rel, text[:80])


def test_a_text_that_only_contains_an_allowed_fragment_is_still_read(tmp_path):
    w = _bad_words()
    rel, text = next(iter(NOT_A_REFUSAL))
    longer = "This call is refused. " + text + " Then %s." % w["term"]
    assert not _allowed("planted.py", longer) and not _allowed(rel, longer)
    assert _planted(tmp_path, "X = %r\n" % longer)


def test_blocks_listing_footer_names_the_board_form(capsys):
    from gnomonkit_cmds import blocks as BL
    BL.cmd_list(type("A", (), {"json": False})())
    out = capsys.readouterr().out
    assert "Switches: guard switches" in out and "terminal" in out.splitlines()[-1], out[-200:]


def test_trust_status_lines_name_the_board_form():
    src = (CORE / "gnomonkit_cmds" / "trust.py").read_text(encoding="utf-8")
    assert src.count("press Trust now on the board (Switches: folder trust)") == 2


def _write(tmp_path, body: str):
    f = tmp_path / "planted.py"
    f.write_text(body, encoding="utf-8")
    return f


def _planted(tmp_path, body: str):
    return _findings(_write(tmp_path, body), "planted.py")[0]


def _bad_words():
    """Built at run time: a terminal-only phrase and a real route phrase."""
    return {"term": "run it in a " + "term" + "inal", "route": "the " + "bo" + "ard"}


def test_sweep_catches_every_word_form_of_a_refusal(tmp_path):
    w = _bad_words()
    for word in ("refuse", "refuses", "refused", "refusing", "blocks", "blocked", "denies", "denied", "not allowed",
                 "may not", "cannot"):
        got = _planted(tmp_path, "X = %r\n" % ("This %s the call. The user must %s." % (word, w["term"])))
        assert got, "the sweep missed a refusal written with %r" % word


def test_sweep_joins_strings_split_across_constants(tmp_path):
    w = _bad_words()
    plus = "X = %r + %r\n" % ("This call is refused. ", "The user must %s." % w["term"])
    implicit = "X = (%r\n     %r)\n" % ("This call is refused. ", "The user must %s." % w["term"])
    lines = "X = [%r, %r]\n" % ("This call is refused.", "The user must %s." % w["term"])
    for body in (plus, implicit, lines):
        assert _planted(tmp_path, body), body
    # and a route in the other half of the same expression vouches for the text
    ok = "X = %r + %r\n" % ("This call is refused. ", "Ask on %s or %s." % (w["route"], w["term"]))
    assert not _planted(tmp_path, ok)


def test_sweep_reads_a_refusal_built_across_statements(tmp_path):
    """#589 hole 1: `.format`, `%` and `+=` on a variable make one text out of two statements."""
    w = _bad_words()
    head, tail = "This call is refused.", "The user must %s." % w["term"]
    probes = {
        "format": "T = %r\nX = T.format(%r)\n" % (head + " {}", "The user must %s." % w["term"]),
        "format with the piece in a variable": "T = %r\nP = %r\nX = T.format(P)\n" % (head + " {}", tail),
        "percent": "T = %r\nX = T %% %r\n" % (head + " %s", tail),
        "percent with the piece in a variable": "T = %r\nP = %r\nX = T %% P\n" % (head + " %s", tail),
        "plus-equals": "msg = %r\nmsg += %r\nraise SystemExit(msg)\n" % (head, " " + tail),
        "plus-equals in a function": "def f():\n    msg = %r\n    msg += %r\n    return msg\n" % (head, " " + tail),
        "plus": "a = %r\nX = a + %r\n" % (head, " " + tail),
        "rebuilt from itself": "m = %r\nm = m + %r\n" % (head, " " + tail),
    }
    for name, body in probes.items():
        assert _planted(tmp_path, body), "the sweep missed a refusal built by %s:\n%s" % (name, body)
    # a route in either piece vouches for the whole text
    route = "Ask on %s or %s." % (w["route"], w["term"])
    ok = {
        "format": "T = %r\nX = T.format(%r)\n" % (head + " {}", route),
        "percent": "T = %r\nX = T %% %r\n" % (head + " %s", route),
        "plus-equals": "msg = %r\nmsg += %r\nraise SystemExit(msg)\n" % (head, " " + route),
        "plus-equals, route first": "msg = %r\nmsg += %r\n" % ("See %s. " % w["route"] + head, " " + tail),
    }
    for name, body in ok.items():
        assert not _planted(tmp_path, body), "a route in the other statement should vouch (%s):\n%s" % (name, body)


def test_sweep_does_not_join_a_list_with_the_text_it_receives(tmp_path):
    """`out.append(...)` puts text into a list; it does not build on the list's earlier lines."""
    w = _bad_words()
    body = ("def f(plan):\n    out = [%r]\n    out.append(%r + plan)\n    return out\n"
            % ("It %s the start (started from %s)." % ("blocked", "a " + "term" + "inal"), "More text: "))
    seen = [t for _l, t in _strings(_write(tmp_path, body))]
    assert not any(REFUSAL.search(t) and TERMINAL.search(t) and "More text" in t for t in seen), seen


def test_a_route_word_in_a_condition_does_not_vouch(tmp_path):
    """#589 hole 2: only text the reader is shown counts as a route, not a word the code tests for."""
    w = _bad_words()
    refusal = "This call is refused. The user must %s." % w["term"]
    probes = {
        "conditional expression": "X = (%r if %r in mode else 'ok')\n" % (refusal, w["route"]),
        "comparison": "X = (%r if mode == %r else 'ok')\n" % (refusal, w["route"]),
        "nested call": "X = (%r if mode.startswith(%r) else 'ok')\n" % (refusal, w["route"]),
        "comprehension": "X = [%r for m in modes if m == %r]\n" % (refusal, w["route"]),
        "else branch is a refusal too": "X = ('ok' if %r in mode else %r)\n" % (w["route"], refusal),
    }
    for name, body in probes.items():
        assert _planted(tmp_path, body), "a route word in the condition vouched for the text (%s):\n%s" % (name, body)
    # a route in the shown text, in either branch, still vouches for that branch's text
    ok = "X = (%r if mode else %r)\n" % (refusal + " Ask on %s." % w["route"], "ok")
    assert not _planted(tmp_path, ok)


def test_sweep_does_not_take_a_word_that_contains_board_as_a_route(tmp_path):
    w = _bad_words()
    for fake in ("the " + "key" + "board", "the board_token file", "the board server"):
        text = "This call is refused. The user must %s, see %s." % (w["term"], fake)
        assert _planted(tmp_path, "X = %r\n" % text), fake


def test_sweep_keeps_unrelated_table_entries_apart(tmp_path):
    w = _bad_words()
    body = "T = {'a': %r, 'b': %r}\n" % ("This call is refused. The user must %s." % w["term"], "Ask on %s." % w["route"])
    assert _planted(tmp_path, body)


def test_sweep_block_footers_name_a_route():
    import gk_blocks as B
    bad = [b["id"] for b in B.BLOCKS if TERMINAL.search(b["off"]) and not ROUTE.search(b["off"])]
    # a profile or CLI command alone, with no board or orchestrator route, is a terminal-only route
    bad += [b["id"] for b in B.BLOCKS
            if re.search(r"gnomonkit (?:usage|profile|blocks)\b", b["off"]) and not ROUTE.search(b["off"])]
    assert not bad, "block switch sentences with no route but a command: %s" % bad


def test_named_board_places_exist():
    """The other places a text names on the board page (the Usage limits form, the Week section, Trust now,
    the Switches heading itself) are in the page the board draws."""
    board = (PLUGINS / "interjector" / "interjector" / "board.py").read_text(encoding="utf-8")
    texts = [t for path, _rel in _plugin_files() for _l, t in _strings(path)]
    places = {
        "Usage limits": (r"Usage limits form", r'<h2 class="group">Usage limits</h2>'),
        "the Week section": (r"the Week section", r'<section class="week">'),
        "Trust now": (r"\bTrust now\b", r'"Trust now"'),
        "Switches": (r"\bSwitches: ", r'<h2 class="group">Switches</h2>'),
    }
    for name, (said, drawn) in places.items():
        assert any(re.search(said, t) for t in texts), "no text names %s: the check is stale" % name
        assert drawn in board, "texts name %s but the board page does not draw it" % name


def test_grants_refusal_names_the_board_and_the_owner_step(monkeypatch):
    """What dispatch.py prints to an agent whose session no grant covers (gk_grants._refusal_text)."""
    import gk_grants as G
    for status in ("no-grant", "missing", "malformed", "unreadable", "version"):
        d = G.Decision("deny", "start", "claude", "/example/from", "/example/to", None, "no grant covers it",
                       status, "/example/grants.toml")
        text = G.refusal_text(d, "gnomonkit")
        assert "Switches: grants" in text and "needs-owner" in text and "`say`" in text, (status, text)
        assert not TERMINAL.search(text), (status, text)
    # the deep-folder variant (a `/*` grant that does not reach this project) has its own text
    class _Grant:
        index = 1

        @staticmethod
        def describe():
            return "example"

    monkeypatch.setattr(G, "depth_fix", lambda d: (_Grant, "example-source"))
    monkeypatch.setattr(G, "depth_command", lambda src, prog: "example-command")
    d = G.Decision("deny", "start", "claude", "/example/from", "/example/to", None, "no grant covers it",
                   "no-grant", "/example/grants.toml")
    text = G.refusal_text(d, "gnomonkit")
    assert "uses `/*`" in text and "Switches: grants" in text and "needs-owner" in text, text
    assert not TERMINAL.search(text), text


def test_named_board_forms_exist():
    """Every `Switches: <form>` a text names is a heading the board page has."""
    board = (PLUGINS / "interjector" / "interjector" / "board.py").read_text(encoding="utf-8")
    headings = {h.lower() for h in re.findall(r"<h3>([^<]+)</h3>", board)}
    named = set()
    for path, rel in _plugin_files():
        for _line, text in _strings(path):
            for m in re.finditer(r"Switches: ([A-Za-z' ]+?)(?:,|\)|;|\.|$| on the)", text):
                named.add(m.group(1).strip())
    assert named, "no Switches: form is named anywhere (the sweep is broken)"
    missing = sorted(n for n in named if not any(n.lower() in h for h in headings))
    assert not missing, "texts name board forms that do not exist: %s" % missing


def test_needs_owner_command_exists():
    script = PLUGINS / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    r = subprocess.run([sys.executable, str(script), "needs-owner", "--help"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "--title" in r.stdout and "--command" in r.stdout


def _no_terminal_route(text: str, *, route=ROUTE):
    assert route.search(text), text
    assert not (TERMINAL.search(text) and not route.search(text)), text


# ---- one test per text ------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["session:may not start a session in a made-up folder", "grants", "setup", "trust", "trust-state",
                                  "usage", "roles", "boardtoken", "tokens", "ci", "switches", "blocks", "profile", "picks"])
def test_grants_guard_messages_name_a_route(kind):
    import grants_guard as GG
    text = GG._message(kind)
    assert "BLOCKED by the grants guard" in text
    assert ROUTE.search(text), text
    assert not TERMINAL.search(text), text
    assert "dispatch.py needs-owner" in text or "board" in text, text


def test_grants_guard_session_text_names_the_board_and_the_owner_step():
    import grants_guard as GG
    text = GG._message("session:no grant covers it")
    assert "board" in text and "needs-owner" in text
    assert "`say`" in text and "orchestrator" in text
    assert not TERMINAL.search(text)


def test_grants_guard_picks_text_names_the_board_route():
    import grants_guard as GG
    text = GG._message("picks")
    assert "the Week section" in text and "needs-owner" in text
    assert not TERMINAL.search(text)


def test_op_token_guard_text_names_the_board_form():
    import op_token_guard as OG
    text = OG.fix("EXAMPLE_VAR")
    assert "board" in text and "token access" in text.lower() and "needs-owner" in text
    assert not TERMINAL.search(text)


def test_ci_guard_refusals_name_the_board_answer():
    import ci_guard as CG
    for rule, root in (("allow-list", ""), ("workflow", "<dir>"), ("trigger", "<dir>")):
        text = CG.refusal(rule, "example-project", root)
        assert "board" in text and "ci request" in text, text
        assert "ask the user" not in text.lower(), text
        if rule != "allow-list":
            assert "yourself (it files the request)" in text, text
        assert not TERMINAL.search(text), text


def test_usage_allocation_texts_name_the_board_and_the_orchestrator():
    import usage_allocation as UA

    import gk_usage as U
    alloc = U.Alloc("example.toml", "ok", {"budget": {"weekly": 100, "unit": "usd"}})
    st = {"label": "example", "fraction": 1.0, "used": 10, "cap": 10, "share": 50, "folder": "example"}
    state = {"week": "2026-W01", "source": None}
    for fn in (UA.warn_text, UA.block_text):
        text = fn(alloc, st, state)
        assert "board" in text and "orchestrator" in text and not TERMINAL.search(text), text


def test_block_switch_sentences_that_were_terminal_only():
    import gk_blocks as B
    for bid in ("approval_watch", "usage_allocation", "dispatch_cap", "ci_runners"):
        off = B.BY_ID[bid]["off"]
        assert ROUTE.search(off), (bid, off)
        assert not TERMINAL.search(off), (bid, off)
    assert "needs-owner" in B.BY_ID["dispatch_cap"]["off"]


def test_tokens_refusal_names_the_board_form():
    from gnomonkit_cmds import tokens as TK

    class D:
        reason = "no entry"
        project = "example-project"
        variable = "EXAMPLE_VAR"

    text = TK.refusal(D(), "gnomonkit")
    assert "board" in text and "token access" in text.lower() and "needs-owner" in text
    assert not TERMINAL.search(text)


@pytest.mark.parametrize("mod,fn", [("grants", "security_setup"), ("trust", "security_setup"), ("blocks", "security_setup")])
def test_wizard_refusals_name_the_board_and_the_owner_step(mod, fn):
    import importlib
    M = importlib.import_module("gnomonkit_cmds." + mod)
    from gnomonkit_cmds import _common as C
    with pytest.raises(C.CommandError) as e:
        getattr(M, fn)(None)
    msg = str(e.value)
    assert "board" in msg and "needs-owner" in msg, msg
    assert not TERMINAL.search(msg), msg


def test_setup_security_refusal_names_the_board_and_the_owner_step():
    from gnomonkit_cmds import setup as S
    from gnomonkit_cmds import _common as C
    with pytest.raises(C.CommandError) as e:
        S.security(None)
    assert "board" in str(e.value) and "needs-owner" in str(e.value) and not TERMINAL.search(str(e.value))


def test_confirm_refusal_names_the_board_and_the_owner_step():
    from gnomonkit_cmds import _common as C
    import io
    with pytest.raises(C.CommandError) as e:
        C.require_tty("word", stdin=io.StringIO(""), stdout=io.StringIO())
    assert "board" in str(e.value) and "needs-owner" in str(e.value) and not TERMINAL.search(str(e.value))


def test_week_picks_refusal_names_the_board_and_the_owner_step():
    from gnomonkit_cmds import _roadmap as R
    from gnomonkit_cmds import _common as C
    try:
        R.owner_only("pick", False)
    except C.CommandError as e:
        assert "board" in str(e) and "needs-owner" in str(e) and not TERMINAL.search(str(e))
    else:
        pytest.fail("owner_only did not refuse a non-terminal caller")


def test_usage_watch_stop_order_names_the_board():
    from interjector import usagewatch as UW
    text = UW.message("stop", 95.0, 90.0, 0.0)
    assert "STOP ORDER" in text
    assert "Usage limits form" in text and "orchestrator" in text
    assert not TERMINAL.search(text), text


def test_dispatch_folder_trust_refusals_name_the_owner_step():
    text = (PLUGINS / "interjector" / "skills" / "session-dispatch" / "dispatch.py").read_text(encoding="utf-8")
    assert "Only the user changes that, in a terminal" not in text
    assert "The user fixes it in an editor, or in a terminal" not in text


def _dispatch_module():
    import importlib.util
    script = PLUGINS / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_for_trust_fix_538", str(script))
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    return D


@pytest.mark.parametrize("folder", ["/example/project", "C:/Example Dir/my project", "/example/it" + chr(39) + "s here",
                                    "/example/say " + chr(34) + "hi" + chr(34)])
def test_trust_fix_step_names_the_folder_in_prose_and_joins_nothing(folder):
    """The step is handed to the owner's shell, which may be PowerShell 5.1 (no `&&`) or cmd (no single quotes),
    and a folder may hold a quote: the command is `claude` alone and the folder is named in the step's text."""
    D = _dispatch_module()
    text = D.trust_fix_text(folder)
    assert "needs-owner" in text and '--command "claude"' in text, text
    assert "--body-file" in text and "open a terminal in %s, then run: claude" % folder in text, text
    assert "&&" not in text and "cd " not in text, text
    title = text.split('--title "', 1)[1].split('"', 1)[0]
    name = folder.rsplit("/", 1)[-1]
    expect = "trust " + (name if re.fullmatch(r"[\w .\-]+", name) else "a folder")
    assert title == expect, (title, expect)
    assert not set(chr(39) + chr(34) + chr(96) + "$") & set(title), title
