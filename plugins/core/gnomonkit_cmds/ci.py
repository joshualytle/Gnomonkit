"""gnomonkit ci: ask for, approve or deny CI runners in a project the CI-runner guard refuses.

    gnomonkit ci list [--json]                                   the allowed projects, the answers and open requests
    gnomonkit ci request --project DIR --reason TEXT [--json]    ask the user for a runner (an agent may run this)
    gnomonkit ci request --from-log                              turn old ci-justification records into requests
    gnomonkit ci allow DIR                                       approve: the project may use CI runners (the owner's)
    gnomonkit ci deny DIR                                        decline: it stays blocked (the owner's)
    gnomonkit ci usage [--refresh] [--json]                      each project's hosted CI minutes against its share

The CI-runner guard (hooks/ci_guard.py) refuses a runner job, a runner start or a workflow run in any project
that is not in delivery.ci_runner_projects. The answer is no: the agent runs the checks locally. When a
check truly can't run on this machine, the agent files a request: one owner-queue item per project (the same
title adds to the open one), with the reason and the exact command that approves it, so it shows under
"Needs you" in `dispatch.py list`. The request is also kept in ~/.gnomonkit/ci-requests.json.

Only the owner answers: on the board (Switches: CI runners, on the phone, with Undo), or in a terminal where
the owner types the word shown (an agent's shell is not a terminal). The grants guard blocks agents from running
them or editing the answers file, ~/.gnomonkit/ci-runners.toml. Each answer is logged in the switch log
(`gnomonkit switches`). `allow` adds the project there and closes its request; `deny` records the
answer and closes the request too, and a denied project can't file again until you allow it. A request
nobody answers keeps the project blocked.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import time

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import ci_guard as G  # noqa: E402

REQUESTS_NAME = "ci-requests.json"
HEADER = ("Gnomonkit CI-runner answers: the projects you allowed CI runners in (state = allowed), besides\n"
          "delivery.ci_runner_projects, and the ones you declined (state = denied).\n"
          "Only you change this file, with `gnomonkit ci allow` or `gnomonkit ci deny` (the board, or a terminal).\n"
          "Comments are not kept; the previous version is saved beside this file as ci-runners.toml.bak.")
LAYOUT = [("", ["version"]), ("project", ["folder", "state", "at", "request"])]
VERSION = 1


def register(sub) -> None:
    p = sub.add_parser("ci", help="ask for, approve or deny CI runners in a project the CI-runner guard refuses",
                       description=__doc__.split("\n\n")[0])
    cs = p.add_subparsers(dest="ci_cmd", metavar="<list|request|allow|deny|usage>")
    q = cs.add_parser("list", help="the allowed projects, your answers and the open requests")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_list)
    q = cs.add_parser("request", help="ask the user to allow CI runners in a project (files an owner-queue item)")
    q.add_argument("--project", metavar="DIR", help="the project (a worktree counts as its project; default: here)")
    q.add_argument("--reason", help="why the check can't be verified locally")
    q.add_argument("--repo", metavar="OWNER/NAME", help="the private repository for the owner queue "
                   "(default: the project's own, else the work repository)")
    q.add_argument("--from-log", action="store_true",
                   help="file a request for each project in the old ci-justification log, then rename the log")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_request)
    q = cs.add_parser("allow", help="approve: the project may use CI runners (the owner's)")
    q.add_argument("folder", metavar="DIR")
    q.add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)
    q.set_defaults(func=cmd_allow)
    q = cs.add_parser("deny", help="decline: the project stays blocked (the owner's)")
    q.add_argument("folder", metavar="DIR")
    q.add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)
    q.set_defaults(func=cmd_deny)
    q = cs.add_parser("usage", help="each project's hosted CI minutes this month against its reserved share")
    q.add_argument("--refresh", action="store_true", help="read the account's usage report again now")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_usage)
    p.set_defaults(func=cmd_list, json=False)


# ---- state ---------------------------------------------------------------------------------------------
def project_of(raw: str | None) -> str:
    return os.path.normpath(G.project_root(os.path.abspath(os.path.expanduser(raw or os.getcwd()))))


def _key(folder: str) -> str:
    return G._norm(folder)


def requests_path() -> str:
    return os.path.join(C.gnomonkit_home(), REQUESTS_NAME)


def load_requests() -> dict:
    try:
        with open(requests_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_requests(data: dict) -> None:
    C.atomic_write(requests_path(), json.dumps(data, indent=1, sort_keys=True) + "\n", mode=0o644)


def answers() -> dict:
    """{key: entry} from ci-runners.toml."""
    return {_key(r["folder"]): r for r in G.approved_entries()}


def _check_answers_readable() -> None:
    path = G.approved_path()
    if os.path.exists(path) and not G.approved_entries():
        try:
            import gk_grants as GR
            with open(path, encoding="utf-8-sig") as fh:
                data = GR.parse_toml(fh.read())
            if isinstance(data, dict) and not data.get("project"):
                return
        except Exception:  # noqa: BLE001
            pass
        raise C.CommandError("%s can't be read, so it is left as it is. Fix it in an editor, or move it aside."
                             % path)


def save_answer(folder: str, state: str, request: str = "", row: dict | None = None) -> str:
    """Write the folder's answer (or `row` as it was, for an undo; state "" removes the folder's row)."""
    _check_answers_readable()
    rows = [r for r in G.approved_entries() if _key(r["folder"]) != _key(folder)]
    if row is None and state:
        row = {"folder": folder, "state": state, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if request:
            row["request"] = request
    if row is not None:
        rows.append(row)
    text = C.dumps({"version": VERSION, "project": rows}, LAYOUT, HEADER)
    path = G.approved_path()
    try:
        with open(path, "rb") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = None
    if old is not None:
        C.atomic_write(path + ".bak", old)
    C.atomic_write(path, text)
    return path


def setting_entries() -> list:
    return G.allow_list()


def state_of(folder: str) -> str:
    """'allowed' (the setting or your approval), 'denied', 'off' (the guard is off) or 'blocked'."""
    entries = setting_entries()
    if not entries:
        return "off"
    if G.allowed(entries, folder):
        return "allowed"
    a = answers().get(_key(folder))
    if a and a.get("state") in ("allowed", "denied"):
        return a["state"]
    return "blocked"


# ---- list ----------------------------------------------------------------------------------------------
def cmd_list(args) -> int:
    reqs = load_requests()
    data = {"setting": setting_entries(), "answers": list(answers().values()),
            "requests": [dict(v, key=k) for k, v in sorted(reqs.items()) if v.get("state", "open") == "open"],
            "answers_file": G.approved_path()}
    if getattr(args, "json", False):
        print(json.dumps(data, indent=1, sort_keys=True))
        return 0
    if not data["setting"]:
        print("The CI-runner guard is off: delivery.ci_runner_projects is empty, so nothing is refused.")
    else:
        print("Allowed by the setting (delivery.ci_runner_projects): %s" % ", ".join(data["setting"]))
    for a in data["answers"]:
        print("%-8s %s (%s)" % (a.get("state"), a.get("folder"), a.get("at") or "?"))
    if not data["requests"]:
        print("No open requests.")
    for r in data["requests"]:
        print("request  %s  %s: %s\n         approve: %s" % (r.get("ref") or "(not filed)", r.get("folder"),
                                                            r.get("reason"), C.command_line("ci", "allow",
                                                                                            '"%s"' % r.get("folder"))))
    return 0


# ---- request -------------------------------------------------------------------------------------------
def cmd_usage(args) -> int:
    """This month's hosted CI minutes per project against its reserved share (hooks/gk_cibudget.py)."""
    import gk_cibudget as CB
    cfg = CB.settings()
    cache = CB.refresh(cfg, force=bool(args.refresh)) if cfg["shares"] else CB.load_cache()
    rep = CB.report(cfg, cache)
    print(json.dumps(rep, indent=1, sort_keys=True) if args.json else "\n".join(CB.lines(rep)))
    return 0


def title_for(folder: str) -> str:
    return "Allow CI runners in %s?" % (os.path.basename(folder.rstrip("\\/")) or folder)


def _file_owner_item(folder: str, reason: str, repo: str | None) -> dict:
    """File (or add to) the owner-queue item for this project's request. Returns the JSON cmd_file emits."""
    from . import _owner_queue as OQ
    from . import work as WK
    body = ("A session asks to use CI runners in `%s`, which is not on the CI-runner list.\n\n"
            "Why it says the check can't be verified locally: %s\n\n"
            "Until you answer, the project stays blocked. To decline: `%s`"
            % (folder, reason, C.command_line("ci", "deny", '"%s"' % folder)))
    ns = argparse.Namespace(repo=repo, title=title_for(folder), body=body, body_file=None,
                            command=C.command_line("ci", "allow", '"%s"' % folder), name=None, json=True)
    here = os.getcwd()
    out = io.StringIO()
    try:
        if os.path.isdir(folder) and not repo:
            os.chdir(folder)      # the owner queue picks the project's own private repository first
        with contextlib.redirect_stdout(out):
            OQ.cmd_file(ns, WK)
    finally:
        os.chdir(here)
    try:
        return json.loads(out.getvalue())
    except ValueError:
        return {}


def request_one(folder: str, reason: str, repo: str | None, session: str = "") -> dict:
    """File one request. Returns {folder, state, ref, filed, message}."""
    st = state_of(folder)
    if st == "off":       # the list may be set soon: the answer is kept for then
        a = answers().get(_key(folder))
        st = a["state"] if a and a.get("state") in ("allowed", "denied") else "blocked"
    if st == "allowed":
        return {"folder": folder, "state": st, "filed": False,
                "message": "%s may already use CI runners: nothing to request." % folder}
    if st == "denied":
        a = answers().get(_key(folder)) or {}
        return {"folder": folder, "state": st, "filed": False,
                "message": "No: the user declined CI runners in %s (%s). Run the checks locally; only the user can "
                           "change that answer." % (folder, a.get("at") or "earlier")}
    r = _file_owner_item(folder, reason, repo)
    reqs = load_requests()
    k = _key(folder)
    prev = reqs.get(k) if isinstance(reqs.get(k), dict) else {}
    asks = int(prev.get("asks") or 0) + 1 if prev.get("state", "open") == "open" else 1
    reqs[k] = {"folder": folder, "reason": reason, "ref": r.get("ref") or prev.get("ref") or "",
               "session": session or os.environ.get("CLAUDE_CODE_SESSION_ID", "")[:8], "asks": asks,
               "ts": round(time.time(), 3), "state": "open"}
    save_requests(reqs)
    return {"folder": folder, "state": "requested", "filed": True, "ref": reqs[k]["ref"],
            "message": "Requested: %s (%s). It stays blocked until the user answers; run the checks locally "
                       "meanwhile." % (title_for(folder), reqs[k]["ref"] or "owner queue")}


def cmd_request(args) -> int:
    if args.from_log:
        return _from_log(args)
    reason = G.reason_ok(args.reason or "")
    if not reason:
        raise C.CommandError("a request needs --reason: why the check can't be verified locally "
                             "(at least 10 characters, not a placeholder)")
    res = request_one(project_of(args.project), reason, args.repo)
    print(json.dumps(res, indent=1, sort_keys=True) if args.json else res["message"])
    if res["state"] == "requested" and not setting_entries() and not args.json:
        print("(The CI-runner guard is off while delivery.ci_runner_projects is empty; the answer applies once "
              "it is set.)")
    return 0 if res["state"] in ("requested", "allowed") else 1


def _from_log(args) -> int:
    import gk_blocks as B
    rows = B.old_justifications()
    if not rows:
        print("No old ci-justification records to turn into requests.")
        return 0
    by_project: dict = {}
    for r in rows:
        by_project.setdefault(str(r.get("project")), []).append(r)
    results = []
    for project, rs in sorted(by_project.items()):
        folder = _find_folder(project)
        reason = "; ".join(dict.fromkeys(G.reason_ok(x.get("reason")) or "(no reason kept)" for x in rs))[:300]
        reason = "Given as a ci-justification before the request process (%s): %s" % (
            ", ".join(sorted({str(x.get("rule")) for x in rs})), reason)
        results.append(request_one(folder, reason, args.repo, str(rs[-1].get("session") or "")))
    done = os.path.exists(B.justification_path())
    if done:
        os.replace(B.justification_path(), B.justification_path() + ".converted")
    if args.json:
        print(json.dumps(results, indent=1, sort_keys=True))
    else:
        for r in results:
            print(r["message"])
    return 0


def _find_folder(project: str) -> str:
    """The old log kept a folder name: the open request's folder, else ~/<projects>/<name> if it exists."""
    for v in load_requests().values():
        if isinstance(v, dict) and os.path.basename(str(v.get("folder", "")).rstrip("\\/")).lower() == project.lower():
            return v["folder"]
    for base in (os.path.dirname(os.getcwd()), os.getcwd()):
        cand = os.path.join(base, project)
        if os.path.isdir(cand):
            return os.path.normpath(cand)
    return project


# ---- the user's answer ---------------------------------------------------------------------------------
WHERE = "Switches: CI runners"


def _close_request(folder: str, verdict: str) -> str:
    """Close the project's open owner-queue item with the verdict; mark the request answered. Returns the ref."""
    reqs = load_requests()
    k = _key(folder)
    req = reqs.get(k) if isinstance(reqs.get(k), dict) else None
    if not req:
        return ""
    ref = str(req.get("ref") or "")
    req.update(state=verdict, answered=round(time.time(), 3))
    save_requests(reqs)
    if ref:
        from . import work as WK
        try:
            repo, n = WK.parse_ref(ref)
            note = ("Approved: CI runners are allowed in this project." if verdict == "allowed"
                    else "Declined: the project stays blocked from CI runners; run the checks locally.")
            WK._comment(repo, n, "owner-done", note)
            WK._gh(["issue", "close", str(n), "--repo", repo])
        except C.CommandError as e:
            print("gnomonkit: the answer is saved, but %s could not be closed (%s); close it by hand." % (ref, e),
                  file=sys.stderr)
    return ref


def _answer(args, state: str) -> int:
    from . import switches as SW
    who = SW.owner(args, "ci " + ("allow" if state == "allowed" else "deny"), WHERE)
    folder = project_of(args.folder)
    if state == "allowed":
        print("%s will be allowed to use CI runners (runner jobs, runner starts, workflow runs)." % folder)
    else:
        print("%s will stay blocked from CI runners, and its request is declined." % folder)
    from . import grants as GC
    SW.confirm(who, GC.confirm_word("allow" if state == "allowed" else "confirm"))
    req = (load_requests().get(_key(folder)) or {}).get("ref", "")
    old = answers().get(_key(folder))
    paths = []
    SW.change("ci-answer", who, "%s CI runners in %s" % ("allow" if state == "allowed" else "deny", folder),
              {"folder": folder, "old": old, "new": state},
              lambda: paths.append(save_answer(folder, state, req)), loosened=state == "allowed")
    path = paths[0]
    ref = _close_request(folder, state)
    print("Saved in %s.%s" % (path, (" Closed %s." % ref) if ref else ""))
    if state == "allowed" and not setting_entries():
        print("Note: the CI-runner guard is off (delivery.ci_runner_projects is empty), so nothing is refused yet.")
    return 0


def cmd_allow(args) -> int:
    return _answer(args, "allowed")


def cmd_deny(args) -> int:
    return _answer(args, "denied")


def undo_answer(u, who) -> str:
    """Put the folder's answer back as it was before (or take it out when there was none). Refused when the
    answer has changed since, so an undo never overwrites a later answer."""
    folder, old, new = (u or {}).get("folder"), (u or {}).get("old"), (u or {}).get("new")
    if not isinstance(folder, str) or not folder or new not in ("allowed", "denied") or not (
            old is None or (isinstance(old, dict) and old.get("state") in ("allowed", "denied")
                            and isinstance(old.get("folder"), str) and _key(old["folder"]) == _key(folder)
                            and set(old) <= {"folder", "state", "at", "request"})):
        raise C.CommandError("that log row is not a well-formed CI answer, so it can't be undone")
    now = answers().get(_key(folder))
    if not now or now.get("state") != new:
        raise C.CommandError("the answer for %s has changed since (it is now %s), so undoing it would overwrite the "
                             "later answer" % (folder, (now or {}).get("state") or "none"))
    save_answer(folder, "", row={k: str(v) for k, v in old.items()} if old else None)
    return "CI runners in %s back to %s" % (folder, old["state"] if old else "no answer")
