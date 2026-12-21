"""The board over HTTP, on this machine only: `dispatch board --serve [--port N]`.

Serves the board page, `/board.json`, `/health.json` (the session health check for an app) and `/journal.json?days=N`
(the activity journal's feed, core `journal feed --json`; all three JSON shapes are documented in
docs/WHAT-NEEDS-YOU.md) on 127.0.0.1.
The owner reaches it through their own private tunnel; the server itself binds the loopback address and
nothing else, and refuses every request that does not carry the token.

The token is generated on first run and kept in a private file next to the board; the `dispatch.board_token`
setting (GNOMONKIT_DISPATCH_BOARD_TOKEN) is ignored, since a session can set it. A GET sends it as `?token=` or in the `X-Board-Token` header; a POST only in the header, which a
cross-site form cannot set.

Write actions (POST /api/<action>, a JSON body), each logged to the audit log without the token:

    done     {ref}                                    clear a needs-you item
    message  {session, text}                          queue a note for a session (its next step)
    spawn    {project, role, task, work, host}        dispatch spawn
    new-project {name, task, repo?, create_repo?}     dispatch new-project (a folder, a private repo, its primary)
    stop     {id}                                     stop a sub
    archive  {id}                                     archive a finished sub
    answer   {answers: [{item, answer, session?, urgency?, after?, id?}]} or one {item, answer, ...}
                                                      queue the owner's answers, each with the board's proof
    answer-confirm {id}                               confirm an answer a session acted on
    item-answer {id, verdict, note?}                  the owner's answer on one owner item (board.json needs_you):
                                                      recorded on the item, sent to its project's session by script
    journal-reply {project, date, entry_id?, entry_title?, text}
                                                      the owner's reply on a journal entry or day: queued for the
                                                      project's primary through the answer queue
    pick     {ref}                                    add an item to the owner's week (core `work week pick`)
    unpick   {ref}                                    take it out again
    rerun    {id}                                     put a failed or stopped queue job back in line (core
                                                      `queue rerun ID --detach`; board.json "queue_reruns")

The owner's switches (core commands with --from-board; each logged in core's switch log, with Undo):

    grants          {op: add, from, to[], except[], actions[], agents}    add an orchestration grant
                    {op: remove, number, expect}                          remove grant N if it still has id expect
    trust-sync      {}                                                    trust the repositories that qualify
    trust-owner     {root, owner}                                         add an account to a trusted root's owners
    trust-ignore    {folder, undo?}                                       stop (or resume) the monitor reporting a folder
    tokens          {op: allow, var, projects[]} | {op: revoke, number, expect}
                    {op: session-vars, action: add|remove, name} | {op: op-var, name}
    ci              {op: allow|deny, folder}                              answer a CI-runner request
    agent-jobs-cap  {amount}                                              the agent jobs' monthly cap in USD
    blocks          {id, level: keep|warn|off}                            one guard switch
    pause           {folder, on}                                          pause a project, or resume it (core
                                                                          `paused set FOLDER on|off`; board.json
                                                                          "paused_projects", "projects[].paused";
                                                                          on: true only for a folder or name
                                                                          projects[] lists, else 400)
    switch-undo     {id}                                                  put one logged switch change back
    switch-seen     {id}                                                  stop flagging an orchestrator's change
    rules-undo      {id}                                                  put one logged start-rule change back
    rules-undo-unseen {id: unseen}                                        undo every start-rule change not seen yet
    rules-seen      {id | "all"}                                          stop flagging an orchestrator's rule change

Nothing is done here itself: each action is handed to the injected `run(kind, argv)` (dispatch.py runs its
own commands in a child process; "core" runs core's gnomonkit command with the board token in
GNOMONKIT_BOARD_ACTION, the proof core asks for before an owner-only change from the board), so the server is
tested with a fake and never widens what dispatch or core allow.
Every value is checked first and none may start with "-", so a request cannot add an option.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402
import ij_store as S  # noqa: E402

from interjector import answers as A  # noqa: E402
from interjector import board as B  # noqa: E402
from interjector import pagedata as PD  # noqa: E402 - the answer limits, one place
from interjector import roles as R  # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
SERVER_NAME = "board"         # its record for the health check (interjector/servers.py)
RESTART_HINT = ("restart the board server the way it was started (its logon task, or `dispatch.py board --serve` "
                "again), so it loads the installed version")
MAX_BODY = 64 * 1024
MAX_TEXT = 4000
_WORD = re.compile(r"[^\s-][^\r\n]{0,199}$")
_PROJ_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9])?$")   # dispatch NEW_PROJECT_NAME
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,38}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.@/#-]{0,199}$")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.#/:-]{0,199}$")
_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}$")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}$")
_HEX = re.compile(r"[0-9a-f]{12}$")
_OWNER = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9.-]*/)?[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")   # gk_trust._OWNER
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,99}$")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")
_ENTRY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,99}/\d{4}-\d{2}-\d{2}/\d{1,4}$")
MAX_ITEMS = 20
MAX_REPLY = 2000
_ITEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")       # an owner item's id (interjector/pagedata.py)
JOURNAL_DAYS, JOURNAL_MAX_DAYS = 14, 60


def token_path() -> Path:
    return S.home() / "board_token"


def from_setting_marker() -> Path:
    return token_path().with_name("board_token.from-setting")


def owner_step_marker() -> Path:
    """Present once the owner's step for a missing token has been filed, so it is filed once, not per attempt."""
    return token_path().with_name("board_token.owner-step-filed")


def file_owner_step() -> bool:
    """File the owner's one step for a board with no token yet, once, with the command for THIS install (its path
    worked out now), what it does and how to undo it. True when the step is on file (now or before)."""
    if owner_step_marker().exists():
        return True
    from interjector import ownerq as Q
    # `python` on the owner's PATH, never the interpreter of the caller that was refused (it chooses that path)
    script = Path(__file__).resolve().parents[1] / "skills" / "session-dispatch" / "dispatch.py"
    cmd = f'python "{script}" board --serve'
    body = ("The board has no token yet, so its page will not load from the phone. A session cannot create one: "
            "only you, at a terminal, can. Run the command; it creates the token file and prints your link with the "
            "token. Open that link on the phone to pair it. To undo, delete the file " + str(token_path()) +
            " (the next owner start makes a new token) or rotate the token on the board page.")
    rc, _out, _err = Q.run_core(None, "owner", "file", "--title",
                                "Create the board's token (the phone's board page will not load until you do)",
                                "--body", body, "--command", cmd)
    if rc != 0:
        return False
    try:
        owner_step_marker().parent.mkdir(parents=True, exist_ok=True)
        owner_step_marker().write_text("", encoding="utf-8")
    except OSError:
        pass
    return True


def get_token() -> str:
    """The token: the one in the token file. Nothing else is read after the file exists. With no file, only the
    owner (the one owner path, process ancestry) goes on: a token the old `dispatch.board_token` setting still holds
    is moved into the file once (written whole, logged without the value, marked so the board page asks for a
    rotation), else a new random one is made. Any other caller is refused and the owner's step is filed once: a
    setting is something a session can write, so it is never a source a session may start from."""
    p = token_path()
    try:
        have = p.read_text(encoding="utf-8").strip()
    except OSError:
        have = ""
    if have:
        return have
    if not GR.is_owner():       # a session, or a process no person started (a detached child), makes no token
        file_owner_step()
        raise PermissionError("the board has no token yet, and only the owner creates it. The step is on the owner's "
                              "list; tell the orchestrator through session-dispatch's `say` if it is urgent.")
    old = str(R.setting("board_token") or "").strip()
    if old:
        _write_token(p, old)
        try:
            from_setting_marker().write_text("", encoding="utf-8")
        except OSError:
            pass
        GR.audit_append({"event": "board-token", "action": "moved-from-setting", "kind": "board", "args": [], "exit": 0,
                         "note": "token moved from the setting to the file"})
        return old
    tok = secrets.token_urlsafe(32)
    _write_token(p, tok)
    return tok


def _write_token(p, tok: str) -> None:
    """Write the token whole or not at all: a temporary file in the same folder, then one replace, so a reader (a
    server checking every request, the guard's proof check) never sees an empty or half-written file."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".new")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tok)
    os.replace(str(tmp), str(p))
    try:                                  # a token now exists: after an undo (file deleted) a later refusal files again
        owner_step_marker().unlink()
    except OSError:
        pass


class BadRequest(ValueError):
    pass


def _field(body: dict, name: str, rx=_WORD, required: bool = False, limit: int = 200) -> str:
    v = body.get(name)
    if v is None or v == "":
        if required:
            raise BadRequest(f"{name} is required")
        return ""
    if not isinstance(v, str) or len(v) > limit or not rx.match(v):
        raise BadRequest(f"{name} is not valid")
    return v


def _items(body: dict, name: str, rx=_WORD, required: bool = False) -> list:
    """A list of strings (a single string counts as one), each checked like a field."""
    v = body.get(name)
    if isinstance(v, str):
        v = [v] if v.strip() else []
    if v is None:
        v = []
    if not isinstance(v, list) or len(v) > MAX_ITEMS:
        raise BadRequest(f"{name} must be a list of at most {MAX_ITEMS}")
    out = [_field({name: x}, name, rx, True) for x in v]
    if required and not out:
        raise BadRequest(f"{name} is required")
    return out


def _number(body: dict, name: str = "number") -> str:
    n = body.get(name)
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 10000:
        raise BadRequest(f"{name} must be a whole number from 1")
    return str(n)


def _switch(action: str, body: dict) -> tuple | None:
    """The owner's switches: (kind, argv) for core, or None when `action` is not one of them."""
    if action == "grants":
        op = body.get("op")
        if op == "add":
            argv = ["grants", "add", "--from", _field(body, "from", _WORD, True)]
            for t in _items(body, "to", _WORD, True):
                argv += ["--to", t]
            for t in _items(body, "except"):
                argv += ["--except", t]
            argv += ["--actions", ",".join(_items(body, "actions", _NAME, True))]
            agents = _items(body, "agents", _NAME)
            if agents:
                argv += ["--agents", ",".join(agents)]
            return "core", argv + ["--from-board"]
        if op == "remove":
            return "core", ["grants", "remove", _number(body), "--expect", _field(body, "expect", _HEX, True),
                            "--from-board"]
        raise BadRequest("op must be add or remove")
    if action == "trust-sync":
        return "core", ["trust", "sync", "--from-board"]
    if action == "trust-owner":
        return "core", ["trust", "owner-add", "--root", _field(body, "root", _WORD, True),
                        "--owner", _field(body, "owner", _OWNER, True), "--from-board"]
    if action == "trust-ignore":
        argv = ["trust", "ignore", _field(body, "folder", _WORD, True)]
        if body.get("undo") is True:
            argv.append("--undo")
        return "core", argv + ["--from-board"]
    if action == "tokens":
        op = body.get("op")
        if op == "allow":
            argv = ["tokens", "allow", "--var", _field(body, "var", _VAR, True)]
            for p in _items(body, "projects", _WORD, True):
                argv += ["--project", p]
            return "core", argv + ["--from-board"]
        if op == "revoke":
            return "core", ["tokens", "revoke", _number(body), "--expect", _field(body, "expect", _VAR, True),
                            "--from-board"]
        if op == "session-vars":
            act = body.get("action")
            if act not in ("add", "remove"):
                raise BadRequest("action must be add or remove")
            return "core", ["tokens", "session-vars", act, _field(body, "name", _VAR, True), "--from-board"]
        if op == "op-var":
            name = _field(body, "name", _VAR, True)
            return "core", ["tokens", "op-var", name, "--from-board"]
        raise BadRequest("op must be allow, revoke, session-vars or op-var")
    if action == "ci":
        op = body.get("op")
        if op not in ("allow", "deny"):
            raise BadRequest("op must be allow or deny")
        return "core", ["ci", op, _field(body, "folder", _WORD, True), "--from-board"]
    if action == "agent-jobs-cap":
        amt = body.get("amount")
        if isinstance(amt, bool) or not isinstance(amt, int) or not 0 <= amt <= 1000:
            raise BadRequest("amount must be a whole number of dollars from 0 to 1000")
        return "core", ["agent-jobs", "cap", str(amt), "--from-board"]
    if action == "blocks":
        level = body.get("level")
        if level not in ("keep", "warn", "off"):
            raise BadRequest("level must be keep, warn or off")
        return "core", ["blocks", "set", _field(body, "id", _NAME, True), level, "--from-board"]
    if action == "pause":
        # Pause a project (dispatch leaves it alone) or take it off the list: core `paused set`, logged with Undo.
        on = body.get("on")
        if not isinstance(on, bool):
            raise BadRequest("on must be true or false")
        folder = _field(body, "folder", _WORD, True, limit=260)
        if "," in folder:
            raise BadRequest("folder is not valid")
        if on:
            # Only a folder board.json lists in projects[] (by its folder or its name): a typo would otherwise
            # write an entry that pauses nothing now and a same-named folder later. Resuming stays open, so a
            # stale entry can still be taken off.
            if B.known_project(folder) is None:
                raise BadRequest("%s is not one of the projects in the projects folder, so it was not paused; "
                                 "pick a project from the list" % folder)
        return "core", ["paused", "set", folder, "on" if on else "off", "--from-board"]
    if action in ("rules-undo", "rules-seen", "rules-undo-unseen"):
        # The owner undoes a logged start-rule change, or marks the orchestrator's changes as seen.
        rid = _field(body, "id", _ID, True)
        if action == "rules-undo-unseen":
            return "dispatch", ["rules", "undo", "unseen", "--why", "undone from the board", "--from-board"]
        if action == "rules-undo" and not _HEX.match(rid):
            raise BadRequest("undo takes one change's id")
        if action == "rules-seen" and rid != "all" and not _HEX.match(rid):
            raise BadRequest("id must be a change's id or all")
        return "dispatch", ["rules", action[6:], rid] + (["--why", "undone from the board"]
                                                        if action == "rules-undo" else []) + ["--from-board"]
    if action in ("switch-undo", "switch-seen"):
        rid = _field(body, "id", _ID, True)
        if action == "switch-undo" and not _HEX.match(rid):
            raise BadRequest("undo takes one change's id")
        if action == "switch-seen" and rid != "all" and not _HEX.match(rid):
            raise BadRequest("id must be a change's id or all")
        return "core", ["switches", action[7:], rid, "--from-board"]
    return None


def _batch_file(answers: list) -> str:
    """Write a batch of answers for the child to read: a private file beside the queues, removed after the run."""
    d = A.answers_dir() / ".incoming"
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(d), prefix="batch-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(answers, fh, ensure_ascii=False)
    return tmp


def _text_file(text: str) -> str:
    """The owner's words for the child to read: a private file beside the answer queues, removed after the run."""
    d = A.answers_dir() / ".incoming"
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(d), prefix="reply-", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    return tmp


def journal_feed(days: int) -> dict:
    """Core's `journal feed --json --days N` in a child process (the activity journal, docs/JOURNAL.md)."""
    from interjector import ownerq as Q
    script = Q.core_script()
    if script is None:
        raise RuntimeError("Gnomonkit core's gnomonkit command was not found")
    r = subprocess.run([sys.executable, str(script), "journal", "feed", "--json", "--days", str(days)],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "").strip()[-300:] or "exit %d" % r.returncode)
    return json.loads(r.stdout)


def build(action: str, body: dict) -> tuple:
    """(kind, argv) for one action, or BadRequest. kind is "dispatch" (a dispatch.py command) or "say"
    (python -m interjector say)."""
    if not isinstance(body, dict):
        raise BadRequest("the body must be a JSON object")
    if action == "done":
        return "dispatch", ["needs-owner", "done", _field(body, "ref", _REF, True), "--note", "cleared from the board"]
    if action == "message":
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise BadRequest("text is required (up to %d characters)" % MAX_TEXT)
        return "say", ["say", "--session", _field(body, "session", _ID, True), text]
    if action == "answer":
        # One answer or a held batch from the owner's needs-me view. The answers go to a private file, never onto the
        # command line; the child (with the board's proof) gives each record the board's proof.
        answers = body.get("answers")
        if isinstance(body.get("answer"), str):
            answers = [{k: body.get(k) for k in ("id", "session", "item", "answer", "urgency", "after")
                        if body.get(k) is not None}]
        if not isinstance(answers, list) or not answers or len(answers) > A.MAX_BATCH:
            raise BadRequest("answers must be a list of 1 to %d answers" % A.MAX_BATCH)
        for n, a in enumerate(answers, 1):
            try:
                A.normalise(a, n)
            except A.QueueError as e:
                raise BadRequest(str(e)) from None
        return "dispatch", ["answers", "add", "--batch-file", _batch_file(answers), "--from-board"]
    if action == "journal-reply":
        # The owner's reply on a journal entry or a project's day: to the project's primary through the answer queue
        # (dispatch journal-reply, with the board's proof). The words go in a private file, never on the command line.
        project = _field(body, "project", _PROJECT, True)
        date = _field(body, "date", _DATE, True)
        entry = _field(body, "entry_id", _ENTRY)
        if entry and not entry.startswith(f"{project}/{date}/"):
            raise BadRequest("entry_id must be an entry of that project and day")
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_REPLY:
            raise BadRequest("text is required (1 to %d characters)" % MAX_REPLY)
        title = " ".join(str(body.get("entry_title") or "").split()).lstrip("-").strip()[:200]
        argv = ["journal-reply", "--project", project, "--date", date]
        if entry:
            argv += ["--entry", entry]
        if title:
            argv += ["--title", title]
        return "dispatch", argv + ["--text-file", _text_file(text), "--from-board"]
    if action == "item-answer":
        # The owner's answer on one item of the owners' dashboard (board.json needs_you): recorded on the item and
        # sent to its project's session by `dispatch items answer`, no model call. The owner's words go in a private file.
        sid = _field(body, "id", _ITEM, True)
        verdict = body.get("verdict")      # the owner's words as sent: never reflowed or cut (refused when too long)
        note = body.get("note") or ""
        if not isinstance(verdict, str) or not verdict.strip() or len(verdict) > PD.MAX_VERDICT:
            raise BadRequest("verdict is required (1 to %d characters)" % PD.MAX_VERDICT)
        if not isinstance(note, str) or len(note) > PD.MAX_NOTE:
            raise BadRequest("note must be text (up to %d characters)" % PD.MAX_NOTE)
        return "dispatch", ["items", "answer", sid, "--json",
                            "--text-file", _text_file(json.dumps({"verdict": verdict, "note": note}))]
    if action == "answer-confirm":
        return "dispatch", ["answers", "confirm", _field(body, "id", _ID, True), "--from-board"]
    if action == "new-project":
        # A new folder under the projects root and its primary (dispatch new-project): a private GitHub repository
        # unless `repo` names an existing one to clone or `create_repo` is false (a local repository only). The
        # command makes the same checks as a spawn and trusts nothing, so a missing grant comes back as its text.
        argv = ["new-project", _field(body, "name", _PROJ_NAME, True, limit=64), "--task",
                _field(body, "task", _WORD, True, limit=300)]
        repo = _field(body, "repo", _REPO)
        create = body.get("create_repo", True)
        if not isinstance(create, bool):
            raise BadRequest("create_repo must be true or false")
        if repo:
            if body.get("create_repo") is True:
                raise BadRequest("give repo (clone) or create_repo (a new private one), not both")
            argv += ["--repo", repo]
        elif create:
            argv.append("--create-repo")
        return "dispatch", argv
    if action == "spawn":
        argv = ["spawn", _field(body, "project", _WORD, True)]
        role = _field(body, "role")
        if role and role not in R.ROLES:
            raise BadRequest("role must be one of: " + ", ".join(R.ROLES))
        for opt, name in (("--role", "role"), ("--task", "task"), ("--work", "work"), ("--host", "host")):
            v = role if name == "role" else _field(body, name, _WORD, limit=300 if name == "task" else 200)
            if v:
                argv += [opt, v]
        if "--work" not in argv:
            argv += ["--no-work", "started from the board"]
        if "--task" not in argv and "--work" not in argv:
            raise BadRequest("give a task or a work item")
        return "dispatch", argv
    if action == "stop":
        return "dispatch", ["stop", _field(body, "id", _ID, True)]
    if action == "archive":
        return "dispatch", ["archive", "--apply", "--finished", "--only", _field(body, "id", _ID, True)]
    if action in ("pick", "unpick"):
        ref = _field(body, "ref", _REF, True)
        if "#" not in ref:
            raise BadRequest("ref must be owner/name#N")
        return "core", ["work", "week", action, ref, "--from-board"]
    if action == "ceiling":
        # The owner's phone sets the plan percent where every project's work stops. A number only: removing
        # a ceiling or a per-project line stays a terminal act.
        pct = body.get("percent")
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 < pct <= 100:
            raise BadRequest("percent must be a number above 0 and at most 100")
        pct = int(pct) if pct == int(pct) else pct
        return "core", ["usage", "ceiling", "all", str(pct), "--from-board"]
    if action == "limits":
        # Every usage limit, set or removed, as the owner (the board token is the owner's proof): the same commands and
        # audit entry as the terminal. {op: ceiling|allow|lift|budget, folder, value, unit}
        op = body.get("op")
        if op not in ("ceiling", "allow", "lift", "budget"):
            raise BadRequest("op must be ceiling, allow, lift or budget")
        if op == "budget":
            amt, unit = body.get("value"), body.get("unit")
            if isinstance(amt, bool) or not isinstance(amt, (int, float)) or amt < 0:
                raise BadRequest("value must be a number, 0 or more")
            if unit not in ("usd", "tokens", "plan"):
                raise BadRequest("unit must be usd, tokens or plan")
            return "core", ["usage", "budget", str(amt), unit, "--from-board"]
        folder = _field(body, "folder", _WORD, True)
        if op == "lift":
            return "core", ["usage", "lift", folder, "--from-board"]
        val = body.get("value")
        if val == "none":
            pass
        elif isinstance(val, bool) or not isinstance(val, (int, float)) or not 0 < val <= 100:
            raise BadRequest("value must be a number above 0 and at most 100, or none to remove it")
        else:
            val = str(int(val) if val == int(val) else val)
        return "core", ["usage", op, folder, val, "--from-board"]
    if action == "orders":
        on = body.get("on")
        if not isinstance(on, bool):
            raise BadRequest("on must be true or false")
        if not on:
            return "core", ["usage", "orders", "off", "--from-board"]
        # An older phone page names a session; the command reads it as that session's project.
        pick = _field(body, "project", _WORD) or _field(body, "session", _ID)
        return "core", ["usage", "orders", "on"] + ([pick] if pick else []) + ["--from-board"]
    if action in ("limit-undo", "limit-seen"):
        # The owner undoes a logged limit change, or marks a loosening the orchestrator made as seen.
        rid = _field(body, "id", _ID, True)
        if action == "limit-undo" and rid == "all":
            raise BadRequest("undo takes one change's id")
        return "core", ["usage", action[6:], rid, "--from-board"]
    if action == "rerun":
        # A failed or stopped heavy-job queue job back in line, as `gnomonkit queue rerun`: the same kind and size,
        # waiting its turn behind the memory floor and game mode. Core refuses what may not run again (finished ok,
        # run again since, stopped for plan usage while that stop holds); --detach answers at once.
        jid = body.get("id")
        if isinstance(jid, str) and jid.isdigit() and len(jid) <= 9:
            jid = int(jid)
        if isinstance(jid, bool) or not isinstance(jid, int) or not 1 <= jid <= 10 ** 9:
            raise BadRequest("id must be a queue job's number")
        return "core", ["queue", "rerun", str(jid), "--detach"]
    out = _switch(action, body)
    if out is not None:
        return out
    raise BadRequest(f"unknown action: {action}")


class Handler(BaseHTTPRequestHandler):
    server_version = "GnomonkitBoard"
    protocol_version = "HTTP/1.0"

    def log_message(self, *a) -> None:    # the audit log is the record; no access log on the console
        pass

    # -- plumbing
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _authed(self, header_only: bool) -> bool:
        have = self.headers.get("X-Board-Token") or ""
        if not have and not header_only:
            have = (parse_qs(urlparse(self.path).query).get("token") or [""])[0]
        # Every request is checked against the token file (the one every reader and every running server shares), so a
        # rotation by any server takes effect in all of them at once; the held value is only for a server built with a
        # token and no file.
        want = GR.board_token() or (self.server.token if self.server.explicit else "")
        return bool(have) and bool(want) and hmac.compare_digest(have.encode("utf-8"), want.encode("utf-8"))

    def _refuse(self) -> None:
        from interjector import servers as SV
        # The server's own version, so a caller can tell an old server from a wrong token (boardclient.py).
        self._json(401, {"ok": False, "error": "a valid token is required", "server_version": SV.plugin_version(),
                         "route": urlparse(self.path).path})

    # -- routes
    def do_GET(self) -> None:
        if not self._authed(header_only=False):
            return self._refuse()
        path = urlparse(self.path).path
        if path == "/health.json":            # the health check for an app (interjector/health.py api())
            from interjector import health as HL
            try:
                return self._json(200, HL.api())
            except Exception as e:  # noqa: BLE001 - a broken file is an answer with the reason, never a dropped request
                return self._json(500, {"ok": False, "error": f"the health check could not be read "
                                                              f"({e.__class__.__name__})"})
        if path == "/journal.json":           # the activity journal's feed for an app (docs/WHAT-NEEDS-YOU.md)
            raw = (parse_qs(urlparse(self.path).query).get("days") or [""])[0]
            try:
                days = int(raw) if raw else JOURNAL_DAYS
            except ValueError:
                days = 0
            if not 1 <= days <= JOURNAL_MAX_DAYS:
                return self._json(400, {"ok": False, "error": "days must be 1 to %d" % JOURNAL_MAX_DAYS})
            try:
                return self._json(200, self.server.journal(days))
            except Exception as e:  # noqa: BLE001 - an answer with the reason, never a dropped request
                return self._json(500, {"ok": False, "error": "the journal could not be read (%s)"
                                                              % e.__class__.__name__})
        board = self.server.collect()
        if path == "/board.json":
            return self._json(200, board)
        if path in ("/", "/board", "/board.html"):
            if board.get("switches"):
                board = dict(board, switches=dict(board["switches"], token_from_setting=from_setting_marker().exists()))
            page = B.render(board, live=GR.board_token() or self.server.token)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        self._json(404, {"ok": False, "error": "not found"})

    def _rotate(self) -> None:
        """The owner's proof is the current token (this request carried it): write a new random one, keep it in
        the file every reader reads and in this server, and show the new link in this one answer. Logged without
        either token."""
        new = secrets.token_urlsafe(32)
        try:
            _write_token(token_path(), new)
        except OSError as e:
            return self._json(500, {"ok": False, "error": f"the token could not be written ({e.__class__.__name__})"})
        self.server.token = new
        try:
            from_setting_marker().unlink()
        except OSError:
            pass
        GR.audit_append({"event": "board-action", "action": "rotate-token", "kind": "board", "args": [], "exit": 0})
        self._json(200, {"ok": True, "exit": 0, "link": f"/?token={new}",
                         "output": "the board's token was replaced; the old link no longer works"})

    def do_POST(self) -> None:
        if not self._authed(header_only=True):
            return self._refuse()
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            return self._json(404, {"ok": False, "error": "not found"})
        action = path[len("/api/"):]
        if action == "rotate-token":
            return self._rotate()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise BadRequest("the body is too large")
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            kind, argv = build(action, body)
        except (BadRequest, ValueError) as e:
            return self._json(400, {"ok": False, "error": str(e)})
        try:
            rc, out = self.server.run(kind, argv)
        finally:
            for opt in ("--batch-file", "--text-file"):     # read by the child; not kept
                if opt in argv:
                    try:
                        os.unlink(argv[argv.index(opt) + 1])
                    except (OSError, IndexError):
                        pass
        if kind == "core" and self.server.plans_cache is not None:
            self.server.plans_cache.invalidate()    # the next page shows the pick
        GR.audit_append({"event": "board-action", "action": action, "kind": kind,
                         "args": [a for a in argv if a != body.get("text")][:12],
                         "text_chars": len(body.get("text") or ""), "exit": rc})
        self._json(200 if rc == 0 else 502, {"ok": rc == 0, "exit": rc, "output": (out or "")[-2000:]})


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, token: str, run, collect=None):
        super().__init__((HOST, port), Handler)
        self.token = token
        self.explicit = False
        self.run = run
        self.journal = journal_feed
        self.plans_cache = None
        if collect is None:
            from interjector import ownerq as Q
            cache = Q.CachedQueue()
            self.plans_cache = plans = Q.CachedPlans()
            from interjector import repolist as RL
            repos = RL.RepoCache()
            collect = lambda: B.collect(queue_cache=cache, plans_cache=plans, repos_cache=repos)    # noqa: E731
        self.collect = collect


def make_server(port: int, run, token: str | None = None, collect=None) -> BoardServer:
    """The server, bound to 127.0.0.1 only (port 0 picks a free one). Refuses an empty token."""
    tok = token or get_token()
    if not tok:
        raise ValueError("no token")
    srv = BoardServer(port, tok, run, collect)
    srv.explicit = bool(token)      # a server built with its own token (tests) may fall back to it; the board never
    return srv


def serve(port: int, run, announce=print) -> int:
    srv = make_server(port, run)
    base = f"http://{HOST}:{srv.server_address[1]}/"
    if GR.is_owner():       # the link with the token is the owner's proof: only the owner is shown it
        announce(f"board: {base}?token={srv.token}")
    else:
        announce(f"board: {base}")
        announce("board: the token is not shown to a session or a detached process; the owner's own link, with "
                 "the token, still works.")
    announce("board: loopback only; reach it through your own private tunnel. Ctrl+C stops it.")
    # Recorded so the health check can say when this process runs older code than the installed plugin.
    from interjector import servers as SV
    SV.register(SERVER_NAME, RESTART_HINT, port=srv.server_address[1])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SV.unregister(SERVER_NAME)
        srv.server_close()
    return 0
