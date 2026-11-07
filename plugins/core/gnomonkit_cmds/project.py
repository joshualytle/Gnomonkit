"""gnomonkit project: start a new project like the existing ones, and bring a repo onto this machine.

    gnomonkit project new NAME [--reference OWNER/NAME] [--root FOLDER] [--yes] [--json]
    gnomonkit project sync [NAME | --all] [--reference OWNER/NAME] [--root FOLDER] [--json]

`new` reads a reference repository and a projects root from the settings (projects.reference_repo,
projects.root; --reference and --root override them), then, in order: creates a PRIVATE repository,
clones it under the root, pushes one empty initial commit (the only direct push, before any rule
exists), copies the reference's merge settings, rulesets or branch protection, labels, issue templates
and self-hosted CI workflows, and opens a pull request that adds CLAUDE.md (from a generic template)
and .claude/settings.json (the reference's plugins and marketplaces). The pull request is left for the
owner to merge. Creating a repository is outward-facing: without --yes the command prints the plan
and creates nothing. In an agent session, the owner's approval of the work item is the approval:
the agent then passes --yes.

`sync` clones a repository that is on GitHub but not under the root, or fetches and fast-forwards an
existing clone that is clean and on its default branch, then makes sure the reference's plugins are
enabled for it. It only adds missing plugin entries, to the clone's untracked
.claude/settings.local.json, and never edits a tracked file. `--all` does it for every repository in
the profile's projects.repos. Nothing here deletes or overwrites anything.

Where the memory plugin is among the reference's plugins, `new` and `sync` end by naming the
memory:integrate-memory skill to run in the clone: that is a skill, not a command, so the agent runs it.
Every GitHub call is `gh`, with the user's own login. Standard library only.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile

from . import _common as C
from . import _work_source as W

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MERGE_KEYS = ("allow_squash_merge", "allow_merge_commit", "allow_rebase_merge", "allow_auto_merge",
              "delete_branch_on_merge", "allow_update_branch", "has_issues", "has_wiki", "has_projects")
RULESET_KEYS = ("name", "target", "enforcement", "conditions", "rules")   # bypass_actors hold ids of the other repo
PROTECTION_FLAGS = ("enforce_admins", "required_linear_history", "allow_force_pushes", "allow_deletions",
                    "required_conversation_resolution")
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_project_template")
BOOTSTRAP_BRANCH = "chore/bootstrap"
CAP = 200


# ---- the parser ----------------------------------------------------------------------------------
def register(sub) -> None:
    p = sub.add_parser("project", help="start a new project like the existing ones; bring a repo onto this machine",
                       description=__doc__.split("\n\n")[0])
    ps = p.add_subparsers(dest="project_cmd", metavar="<new|sync>")
    for name, fn, hlp in (("new", cmd_new, "create a private repo, copy the reference's setup, clone it, open a PR"),
                          ("sync", cmd_sync, "clone or update repos and apply the reference's plugins")):
        q = ps.add_parser(name, help=hlp)
        if name == "new":
            q.add_argument("name", metavar="NAME", help="the repository name (OWNER/NAME, or NAME under the "
                           "reference's owner)")
            q.add_argument("--yes", action="store_true", help="create it (without this, only the plan is printed)")
        else:
            q.add_argument("name", metavar="NAME", nargs="?", help="a repository (OWNER/NAME, or NAME under the "
                           "reference's owner)")
            q.add_argument("--all", action="store_true", help="every repository in the profile's projects.repos")
        q.add_argument("--reference", metavar="OWNER/NAME", help="the repo to copy from (default: projects.reference_repo)")
        q.add_argument("--root", metavar="FOLDER", help="where clones live (default: projects.root)")
        q.add_argument("--json", action="store_true", help="machine-readable output")
        q.set_defaults(func=fn)
    p.set_defaults(func=lambda a: (p.print_help(), 0)[1])


# ---- helpers -------------------------------------------------------------------------------------
def _gh(args, cwd=None) -> str:
    try:
        return W.gh(args, cwd=cwd)
    except W.GhError as e:
        raise C.CommandError(str(e)) from None


def _api(path, method=None, body=None):
    """`gh api PATH` as JSON (None for an empty answer). A dict body is sent as the JSON request body."""
    args = ["api", path]
    tmp = None
    try:
        if method:
            args += ["-X", method]
        if body is not None:
            fd, tmp = tempfile.mkstemp(prefix="gk-project-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(body, fh)
            args += ["--input", tmp]
        out = W.gh(args)
        return json.loads(out) if out.strip() else None
    except W.GhError as e:
        raise _ApiError(str(e), e.kind) from None
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


class _ApiError(Exception):
    def __init__(self, message, kind="failed"):
        super().__init__(message)
        self.kind = kind


def _git(args, cwd, check=True) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise C.CommandError("git could not run (%s)" % type(e).__name__) from None
    if check and r.returncode != 0:
        raise C.CommandError("git %s failed: %s" % (args[0], re.sub(r"\s+", " ", (r.stderr or r.stdout).strip())[:300]))
    return r.stdout.strip()


def _settings(args):
    ref = args.reference or C.setting("projects.reference_repo")[0]
    root = args.root or C.setting("projects.root")[0]
    if not ref or not _REPO.match(ref):
        raise C.CommandError("no reference repository: pass --reference OWNER/NAME or run "
                             "`gnomonkit profile set projects.reference_repo=OWNER/NAME`")
    if not root:
        raise C.CommandError("no projects root: pass --root FOLDER or run "
                             "`gnomonkit profile set projects.root=FOLDER`")
    root = C.resolve_path(root)
    if C.normalise_path(root) == C.normalise_path(os.path.expanduser("~")) or os.path.dirname(root) == root:
        raise C.CommandError("the projects root can't be a drive root or the home folder itself")
    return ref, root


def _full(name: str, ref: str) -> str:
    full = name if "/" in name else "%s/%s" % (ref.split("/")[0], name)
    if not _REPO.match(full) or not _NAME.match(full.split("/")[1]):
        raise C.CommandError("%r is not a repository name (letters, digits, - _ . only)" % name)
    return full


def _file(repo, path):
    """(text) of a file in a GitHub repo, or None when it is not there."""
    try:
        d = _api("repos/%s/contents/%s" % (repo, path))
    except _ApiError as e:
        if e.kind == "not-found":
            return None
        raise C.CommandError(str(e)) from None
    if not isinstance(d, dict) or d.get("encoding") != "base64":
        return None
    return base64.b64decode(d.get("content") or "").decode("utf-8", "replace")


def _dir(repo, path):
    try:
        d = _api("repos/%s/contents/%s" % (repo, path))
    except _ApiError as e:
        if e.kind == "not-found":
            return []
        raise C.CommandError(str(e)) from None
    return [x["path"] for x in d if isinstance(x, dict) and x.get("type") == "file"] if isinstance(d, list) else []


def _reference_plugins(ref: str) -> dict:
    """{"enabledPlugins": {...}, "extraKnownMarketplaces": {...}}: what the reference's committed
    .claude/settings.json turns on (only those two keys, nothing else is copied)."""
    text = _file(ref, ".claude/settings.json")
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = {}
    out = {}
    for k in ("enabledPlugins", "extraKnownMarketplaces"):
        if isinstance(data, dict) and isinstance(data.get(k), dict) and data[k]:
            out[k] = data[k]
    return out


def _wants_memory(plugins: dict) -> bool:
    return any(str(k).startswith("memory@") and v for k, v in (plugins.get("enabledPlugins") or {}).items())


def _identity() -> list:
    """git -c options for the commit identity: the GitHub noreply address, unless the profile allows any."""
    if C.setting("delivery.commit_email")[0] != "noreply":
        return []
    try:
        u = json.loads(W.gh(["api", "user"]))
        return ["-c", "user.name=%s" % u["login"], "-c", "user.email=%d+%s@users.noreply.github.com" % (u["id"], u["login"])]
    except (W.GhError, ValueError, KeyError):
        raise C.CommandError("could not read your GitHub login for the noreply commit address (gh api user)") from None


# ---- new -----------------------------------------------------------------------------------------
def _plan(full, ref, dest, plugins) -> list:
    steps = ["create the PRIVATE repository %s" % full,
             "clone it to %s and push one empty initial commit (the only direct push)" % dest,
             "copy merge settings from %s (rebase-only, linear history if the reference has them)" % ref,
             "copy rulesets, or branch protection where there are none, from %s" % ref,
             "copy labels from %s (and make sure the gk:work labels exist)" % ref,
             "copy issue templates and self-hosted CI workflows from %s, if it has them" % ref,
             "open a pull request %s adding CLAUDE.md and .claude/settings.json (%d plugin(s) from the reference); "
             "it is left for you to merge" % (BOOTSTRAP_BRANCH, len(plugins.get("enabledPlugins") or {}))]
    if _wants_memory(plugins):
        steps.append("then run the memory:integrate-memory skill in the clone (the memory plugin is among the plugins)")
    return steps


def cmd_new(args) -> int:
    ref, root = _settings(args)
    full = _full(args.name, ref)
    dest = os.path.join(root, full.split("/")[1])
    plugins = _reference_plugins(ref)
    steps = _plan(full, ref, dest, plugins)
    if os.path.exists(dest):
        raise C.CommandError("%s already exists; use `gnomonkit project sync %s` for a repository that exists" % (dest, full))
    try:
        W.gh(["repo", "view", full, "--json", "nameWithOwner"])
        raise C.CommandError("%s already exists on GitHub; use `gnomonkit project sync %s`" % (full, full))
    except W.GhError as e:
        if e.kind != "not-found":
            raise C.CommandError(str(e)) from None
    if not args.yes:
        if args.json:
            print(json.dumps({"created": False, "plan": steps}))
        else:
            print("Plan for %s (nothing has been created):" % full)
            for i, s in enumerate(steps, 1):
                print("  %d. %s" % (i, s))
            print("Creating a repository is outward-facing. Re-run with --yes once you approve it.")
        return 0
    ident = _identity()
    done, warnings = [], []
    _gh(["repo", "create", full, "--private"])
    done.append("created %s (private)" % full)
    os.makedirs(root, exist_ok=True)
    _gh(["repo", "clone", full, dest])
    _git([*ident, "commit", "--allow-empty", "-m", "Initial commit"], dest)
    _git(["branch", "-M", "main"], dest)
    _git(["push", "-u", "origin", "main"], dest)
    done.append("cloned to %s with an empty initial commit" % dest)
    for label, fn in (("merge settings", _copy_settings), ("rulesets and branch protection", _copy_rules),
                      ("labels", _copy_labels)):
        try:
            done.append(fn(ref, full))
        except _ApiError as e:
            warnings.append("%s not copied: %s" % (label, e))
    files = {"CLAUDE.md": _claude_md(full.split("/")[1])}
    if plugins:
        files[".claude/settings.json"] = json.dumps(plugins, indent=2) + "\n"
    files.update(_copy_files(ref, warnings))
    pr = _open_pr(full, dest, files, ident)
    done.append("opened the bootstrap pull request: %s" % pr)
    nxt = ["Merge the bootstrap pull request %s once its checks are green." % pr]
    if _wants_memory(plugins):
        nxt.append("In %s run the memory:integrate-memory skill." % dest)
    if args.json:
        print(json.dumps({"created": True, "repo": full, "path": dest, "pr": pr, "done": done,
                          "warnings": warnings, "next": nxt}))
    else:
        for line in done:
            print("done: " + line)
        for line in warnings:
            print("warning: " + line)
        for line in nxt:
            print("next: " + line)
    return 0


def _copy_settings(ref, full) -> str:
    src = _api("repos/" + ref) or {}
    body = {k: src[k] for k in MERGE_KEYS if isinstance(src.get(k), bool)}
    _api("repos/" + full, "PATCH", body)
    return "merge settings copied (%s)" % ", ".join("%s=%s" % (k, str(v).lower()) for k, v in body.items()
                                                    if k.startswith("allow_") and k != "allow_update_branch")


def _copy_rules(ref, full) -> str:
    try:
        listing = _api("repos/%s/rulesets" % ref) or []
    except _ApiError as e:
        if e.kind != "not-found":
            raise
        listing = []
    for item in listing:
        detail = _api("repos/%s/rulesets/%s" % (ref, item["id"]))
        _api("repos/%s/rulesets" % full, "POST", {k: detail[k] for k in RULESET_KEYS if k in detail})
    if listing:
        return "%d ruleset(s) copied (bypass lists are not copied: they name accounts of the reference)" % len(listing)
    branch = (_api("repos/" + ref) or {}).get("default_branch") or "main"
    try:
        prot = _api("repos/%s/branches/%s/protection" % (ref, branch))
    except _ApiError as e:
        if e.kind != "not-found":
            raise
        return "no rulesets or branch protection on the reference; none copied"
    body = {"required_status_checks": None, "restrictions": None, "enforce_admins": False,
            "required_pull_request_reviews": None}
    rsc = prot.get("required_status_checks")
    if rsc:
        body["required_status_checks"] = {"strict": bool(rsc.get("strict")), "contexts": rsc.get("contexts") or []}
    rpr = prot.get("required_pull_request_reviews")
    if rpr:
        body["required_pull_request_reviews"] = {
            "dismiss_stale_reviews": bool(rpr.get("dismiss_stale_reviews")),
            "required_approving_review_count": int(rpr.get("required_approving_review_count") or 0)}
    for k in PROTECTION_FLAGS:
        v = prot.get(k)
        if isinstance(v, dict):
            v = v.get("enabled")
        if isinstance(v, bool):
            body[k] = v
    _api("repos/%s/branches/main/protection" % full, "PUT", body)
    return "branch protection copied"


def _copy_labels(ref, full) -> str:
    labels = json.loads(_gh(["label", "list", "-R", ref, "--json", "name,color,description", "-L", str(CAP)]) or "[]")
    seen = {x["name"] for x in labels}
    for name, (colour, desc) in W.LABELS.items():
        if name not in seen:
            labels.append({"name": name, "color": colour, "description": desc})
    for x in labels:
        _gh(["label", "create", x["name"], "-R", full, "--force", "--color", x.get("color") or "ededed",
             "--description", (x.get("description") or "")[:100]])
    return "%d label(s) copied" % len(labels)


def _copy_files(ref, warnings) -> dict:
    out = {}
    for path in _dir(ref, ".github/ISSUE_TEMPLATE"):
        text = _file(ref, path)
        if text is not None:
            out[path] = text
    for path in _dir(ref, ".github/workflows"):
        text = _file(ref, path)
        if text is not None and "self-hosted" in text:
            out[path] = text
    if not out:
        warnings.append("the reference has no issue templates or self-hosted workflows; none copied")
    return out


def _claude_md(name: str) -> str:
    with open(os.path.join(TEMPLATE, "CLAUDE.md"), encoding="utf-8") as fh:
        return fh.read().replace("{name}", name)


def _open_pr(full, dest, files, ident) -> str:
    _git(["switch", "-c", BOOTSTRAP_BRANCH], dest)
    for rel, text in files.items():
        path = os.path.join(dest, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    _git(["add", "-A"], dest)
    _git([*ident, "commit", "-m", "Set up the project: CLAUDE.md, plugins, templates"], dest)
    _git(["push", "-u", "origin", BOOTSTRAP_BRANCH], dest)
    out = _gh(["pr", "create", "-R", full, "--base", "main", "--head", BOOTSTRAP_BRANCH,
               "--title", "Set up the project", "--body", "Adds CLAUDE.md and the reference's plugin wiring, "
               "issue templates and CI. Created by `gnomonkit project new`."])
    return out.strip().splitlines()[-1] if out.strip() else "(no URL printed)"


# ---- sync ----------------------------------------------------------------------------------------
def cmd_sync(args) -> int:
    ref, root = _settings(args)
    if args.all == bool(args.name):
        raise C.CommandError("give one repository NAME, or --all")
    if args.all:
        names = C.setting("projects.repos")[0] or []
        if not names:
            raise C.CommandError("projects.repos is empty: `gnomonkit profile set projects.repos=OWNER/A,OWNER/B`")
    else:
        names = [args.name]
    plugins = _reference_plugins(ref)
    results = []
    for n in names:
        full = _full(n, ref)
        try:
            results.append(_sync_one(full, root, plugins))
        except C.CommandError as e:
            results.append({"repo": full, "status": "failed", "detail": str(e)})
    memory = _wants_memory(plugins)
    if args.json:
        print(json.dumps({"results": results, "memory_integration": memory}))
    else:
        for r in results:
            print("%s: %s%s" % (r["repo"], r["status"], " (%s)" % r["detail"] if r.get("detail") else ""))
        if memory:
            print("next: in each cloned repo run the memory:integrate-memory skill.")
    return 2 if any(r["status"] == "failed" for r in results) else 0


def _sync_one(full, root, plugins) -> dict:
    dest = os.path.join(root, full.split("/")[1])
    if not os.path.isdir(os.path.join(dest, ".git")):
        if os.path.exists(dest) and os.listdir(dest):
            raise C.CommandError("%s exists and is not a git clone" % dest)
        os.makedirs(root, exist_ok=True)
        _gh(["repo", "clone", full, dest])
        status = "cloned"
    else:
        _git(["fetch", "--prune"], dest)
        status = "fetched"
        branch = _git(["branch", "--show-current"], dest)
        default = _default_branch(dest)
        if _git(["status", "--porcelain"], dest):
            status += ", not updated: uncommitted changes"
        elif branch != default:
            status += ", not updated: on %s, not %s" % (branch or "a detached head", default)
        else:
            r = subprocess.run(["git", "merge", "--ff-only", "origin/" + default], cwd=dest, capture_output=True,
                               text=True, creationflags=NO_WINDOW)
            status = "updated" if r.returncode == 0 else status + ", not updated: not a fast-forward"
    added = _wire(dest, plugins)
    return {"repo": full, "status": status, "path": dest, "plugins_added": added,
            "detail": "enabled %d plugin(s) in .claude/settings.local.json" % len(added) if added else ""}


def _default_branch(dest) -> str:
    head = _git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], dest, check=False)
    return head.split("/", 1)[1] if "/" in head else "main"


def _wire(dest, plugins) -> list:
    """Add the reference's plugins that this clone doesn't enable yet to .claude/settings.local.json."""
    have = {}
    for name in ("settings.json", "settings.local.json"):
        try:
            with open(os.path.join(dest, ".claude", name), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("enabledPlugins"), dict):
            have.update(d["enabledPlugins"])
    want = {k: v for k, v in (plugins.get("enabledPlugins") or {}).items() if k not in have}
    if not want:
        return []
    path = os.path.join(dest, ".claude", "settings.local.json")
    try:
        with open(path, encoding="utf-8") as fh:
            local = json.load(fh)
    except (OSError, ValueError):
        local = {}
    if not isinstance(local, dict):
        return []
    local.setdefault("enabledPlugins", {}).update(want)
    for k, v in (plugins.get("extraKnownMarketplaces") or {}).items():
        local.setdefault("extraKnownMarketplaces", {}).setdefault(k, v)
    C.atomic_write(path, json.dumps(local, indent=2) + "\n")
    return sorted(want)
