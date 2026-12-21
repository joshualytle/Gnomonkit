"""The folder permissions monitor (hooks/gk_trustwatch.py): which known projects a session cannot start in, how a
gap is rated, repeated and cleared, the ignore mark, `gnomonkit trust monitor`, and the poll, board and health
views of it.

Synthetic data only: a made-up home, Gnomonkit folder and Claude config folder under pytest's tmp_path, made-up
repositories (a .git folder with a hand-written config), placeholder owners, and dispatch records written here.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE), str(CORE / "hooks"), str(IJ)):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_grants as G  # noqa: E402
import gk_trust as T  # noqa: E402
import gk_trustwatch as TM  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import trust as TC  # noqa: E402

GH = "https://github.com/"
OWNER = "example-user"
OTHER = "example-vendor"
SCRUB = ("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CONFIG_DIR")
DAY = 86400.0
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(SCRUB) or k in SESSION_VARS:
            monkeypatch.delenv(k, raising=False)
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    gk = h / ".gnomonkit"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    cfg = tmp_path / "claude-config"
    cfg.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setattr(G, "gnomonkit_prog", lambda: "gnomonkit")
    return gk


@pytest.fixture
def projects(tmp_path):
    r = tmp_path / "projects"
    r.mkdir()
    return r


def F(p) -> str:
    return G.resolve(p)


def make_repo(path, owner=OWNER):
    path = Path(path)
    (path / ".git").mkdir(parents=True, exist_ok=True)
    (path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    conf = "[core]\n\tbare = false\n"
    if owner:
        conf += '[remote "origin"]\n\turl = %s%s/%s.git\n' % (GH, owner, path.name)
    (path / ".git" / "config").write_text(conf, encoding="utf-8")
    return path


def make_worktree(main, folder, name="wt1"):
    """A linked worktree of `main` at `folder`, as git lays it out."""
    gdir = Path(main) / ".git" / "worktrees" / name
    gdir.mkdir(parents=True)
    (gdir / "HEAD").write_text("ref: refs/heads/feature\n", encoding="utf-8")
    (gdir / "commondir").write_text("../..\n", encoding="utf-8")
    folder = Path(folder)
    folder.mkdir(parents=True)
    (folder / ".git").write_text("gitdir: %s\n" % gdir, encoding="utf-8")
    return folder


def grants_file(trust=(), grants=()):
    lines = ["version = 1"]
    for t in trust:
        lines.append("\n[[trust]]")
        lines += ["%s = %s" % (k, json.dumps(v)) for k, v in t.items()]
    for g in grants:
        lines.append("\n[[grant]]")
        lines += ["%s = %s" % (k, json.dumps(v)) for k, v in g.items()]
    path = Path(G.grants_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def trusted_root(r, owners=(OWNER,)):
    return {"root": F(r), "level": "trusted", "owners": list(owners)}


def claude_trusts(*folders):
    data = {"numStartups": 1, "projects": {T.cli_key(F(f)): {"hasTrustDialogAccepted": True} for f in folders}}
    Path(T.claude_json_path()).write_text(json.dumps(data), encoding="utf-8")


def work_items(repo, n=1, at=NOW):
    p = Path(G.gnomonkit_home()) / "work" / "items.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    items = [{"number": i + 1, "state": "open", "title": "item %d" % (i + 1)} for i in range(n)]
    read_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
    p.write_text(json.dumps({"version": 1, "repos": {repo: {"items": items, "read_at": read_at}}}), encoding="utf-8")


def record(project, name="alpha:main-v1", started=None, **more):
    rec = {"role": "primary", "project": str(project), "name": name, "done": None, "merged": None, "stopped": None,
           "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started if started is not None else NOW))}
    rec.update(more)
    return rec


def run(store, now=NOW, **kw):
    kw.setdefault("orchestrator", "")
    return TM.check(store=store, now=now, **kw)


# ---- the five acceptance cases ---------------------------------------------------------------------------------
def test_untrusted_with_open_work_is_broken_and_repeats_daily_with_its_age(projects):
    alpha = make_repo(projects / "alpha", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/alpha" % OTHER, 2)
    first = run({"a": record(alpha)})
    assert first["broken"] == 1 and first["findings"][0]["severity"] == TM.BROKEN
    f = first["findings"][0]
    assert f["days"] == 1 and f["kinds"] == ["owner-not-listed"]
    assert "2 open work items" in f["text"] and "BROKEN, day 1" in f["text"]
    assert "add %s to the owners" % OTHER in f["text"] and "trust owner-add" in f["text"]
    rows1 = TM.poll_rows(first)
    later = run({"a": record(alpha)}, now=NOW + 2 * DAY)
    assert later["findings"][0]["days"] == 3 and "day 3" in later["findings"][0]["text"]
    rows3 = TM.poll_rows(later)
    assert rows1[0][0] != rows3[0][0]           # keyed by the day: a new key wakes the poll again


def test_untrusted_with_no_work_is_informational_and_reported_once(projects):
    from interjector import poll as P
    make_repo(projects / "beta", owner=OTHER)
    work_items("%s/other" % OTHER)              # a work list exists, with nothing for this project
    grants_file([trusted_root(projects)])
    claude_trusts()
    res = run({})
    assert res["broken"] == 0 and res["informational"] == 1
    assert res["findings"][0]["severity"] == TM.INFO and "no open work" in res["findings"][0]["text"]
    clock = [NOW]
    t = P.Tick(resume=lambda: {}, queue=lambda: {}, owner=lambda: [], clock=lambda: clock[0],
               trust=lambda: TM.poll_rows(run({}, now=clock[0])))
    state = {}
    assert any("folder permissions" in line for line in t.poll(state))
    clock[0] += 3600
    assert t.poll(state) == []                  # the same informational finding does not wake again


def test_an_ignored_folder_is_silent(projects):
    gamma = make_repo(projects / "gamma", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/gamma" % OTHER)
    TM.save_ignores({G.norm(gamma): {"folder": F(gamma), "at": NOW, "why": "a vendor checkout"}})
    res = run({"g": record(gamma)})
    assert res["findings"] == [] and [i["project"] for i in res["ignored"]] == [F(gamma)]
    assert TM.poll_rows(res) == []


def test_a_worktree_of_an_untrusted_project_is_grouped_under_it(projects):
    delta = make_repo(projects / "delta", owner=OTHER)
    wt = make_worktree(delta, projects / "delta.worktrees" / "feature")
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/delta" % OTHER)
    res = run({"d": record(delta), "w": record(wt, name="sub:main-v1/feature", role="sub")})
    assert [f["project"] for f in res["findings"]] == [F(delta)]
    assert res["findings"][0]["worktrees"] == 1 and "and its 1 worktree" in res["findings"][0]["text"]


def test_a_fixed_gap_clears_and_says_so_once(projects):
    from interjector import poll as P
    eps = make_repo(projects / "epsilon", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/epsilon" % OTHER)
    store = {"e": record(eps)}
    assert run(store)["broken"] == 1
    claude_trusts(eps)                           # the owner accepted the prompt
    grants_file([trusted_root(projects, owners=(OWNER, OTHER))])
    fixed = run(store, now=NOW + 3600)
    assert fixed["findings"] == [] and len(fixed["cleared"]) == 1
    assert "is fixed" in fixed["cleared"][0]["text"]
    clock = [NOW + 7200]
    t = P.Tick(resume=lambda: {}, queue=lambda: {}, owner=lambda: [], clock=lambda: clock[0],
               trust=lambda: TM.poll_rows(run(store, now=clock[0])))
    state = {}
    assert any("is fixed" in line for line in t.poll(state))
    clock[0] += 600
    assert t.poll(state) == []
    clock[0] += DAY
    assert run(store, now=clock[0])["cleared"] == []     # gone once its day is over


# ---- the other gaps ---------------------------------------------------------------------------------------------
def test_trusted_by_hand_but_not_by_its_level_is_informational(projects):
    zeta = make_repo(projects / "zeta", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts(zeta)
    work_items("%s/zeta" % OTHER)
    res = run({"z": record(zeta)})
    assert res["broken"] == 0 and res["findings"][0]["kinds"] == ["level"]
    assert "a new clone of it is not trusted" in res["findings"][0]["text"]


def test_a_qualifying_project_names_trust_now(projects):
    eta = make_repo(projects / "eta")
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/eta" % OWNER)
    f = run({"h": record(eta)})["findings"][0]
    assert f["severity"] == TM.BROKEN and "Trust now" in f["text"] and "trust sync" in f["text"]


def test_missing_orchestration_grants_are_a_gap(projects):
    orch = make_repo(projects / "orch")
    theta = make_repo(projects / "theta")
    grants_file([trusted_root(projects)], [{"from": F(orch), "to": [F(theta)], "actions": ["spawn"], "agents": ["claude"]}])
    claude_trusts(orch, theta)
    work_items("%s/theta" % OWNER)
    f = run({"t": record(theta)}, orchestrator=str(orch))["findings"][0]
    assert f["kinds"] == ["grants"] and f["severity"] == TM.BROKEN
    assert "message/stop" in f["text"] and "--actions message,stop" in f["text"]


def test_an_unreadable_grants_file_is_named_not_called_missing_grants(projects):
    orch = make_repo(projects / "orch")
    rho = make_repo(projects / "rho")
    grants_file([trusted_root(projects)], [{"from": F(orch), "to": [F(rho)], "actions": ["spawn"]}])  # no agents
    claude_trusts(orch, rho)
    f = run({}, orchestrator=str(orch))["findings"][0]
    assert f["kinds"] == ["grants"] and "is malformed" in f["text"] and "no grant allows it" not in f["text"]


def test_a_never_level_is_deliberate_so_informational(projects):
    iota = make_repo(projects / "iota")
    grants_file([{"root": F(projects), "level": "never"}])
    claude_trusts()
    work_items("%s/iota" % OWNER)
    f = run({"i": record(iota)})["findings"][0]
    assert f["severity"] == TM.INFO and f["kinds"] == ["level-never"]


def test_projects_under_a_trusted_root_are_found_without_a_dispatch_record(projects):
    make_repo(projects / "group" / "kappa", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    res = run({})
    assert [f["name"] for f in res["findings"]] == ["kappa"] and res["checked"] == 1


def test_a_paused_project_is_not_broken(projects):
    lam = make_repo(projects / "lam", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/lam" % OTHER)
    f = run({"l": record(lam)}, paused=["lam"])["findings"][0]
    assert f["severity"] == TM.INFO and "paused" in f["text"]


def test_an_old_finished_session_is_not_work(projects):
    mu = make_repo(projects / "mu", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    store = {"m": record(mu, started=NOW - 30 * DAY), "n": record(mu, name="mu:x", done="yes")}
    assert run(store)["findings"][0]["severity"] == TM.INFO


# ---- the command -----------------------------------------------------------------------------------------------
def test_trust_monitor_exit_codes(projects, capsys):
    nu = make_repo(projects / "nu", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    ns = type("A", (), {"json": False})()
    assert TC.cmd_monitor(ns) == TC.MONITOR_INFO
    roles = Path(G.gnomonkit_home()) / "dispatch" / "roles.json"
    roles.parent.mkdir(parents=True, exist_ok=True)
    roles.write_text(json.dumps({"x": record(nu, started=time.time())}), encoding="utf-8")
    assert TC.cmd_monitor(ns) == TC.MONITOR_BROKEN
    assert "BROKEN" in capsys.readouterr().out
    claude_trusts(nu)
    grants_file([trusted_root(projects, owners=(OWNER, OTHER))])
    ns.json = True
    assert TC.cmd_monitor(ns) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["findings"] == [] and len(out["cleared"]) == 1


def test_trust_ignore_is_the_owners_switch(projects, monkeypatch):
    xi = make_repo(projects / "xi", owner=OTHER)
    args = type("A", (), {"folder": str(xi), "undo": False, "why": "", "from_board": False})()
    with pytest.raises(C.CommandError) as e:
        TC.cmd_ignore(args)                     # no terminal, no board token: a session's call is refused
    assert "owner's switch" in str(e.value)
    assert TM.load_ignores() == {}
    args.from_board = True
    with pytest.raises(C.CommandError):
        TC.cmd_ignore(args)                     # --from-board without the board's token
    assert TM.load_ignores() == {}
    from gnomonkit_cmds import switches as SW
    monkeypatch.setattr(SW, "board_proof", lambda: True)
    assert TC.cmd_ignore(args) == 0
    assert list(TM.load_ignores()) == [G.norm(xi)]
    args.undo = True
    assert TC.cmd_ignore(args) == 0 and TM.load_ignores() == {}


def test_the_guard_lets_agents_read_the_monitor_but_not_ignore():
    import grants_guard as GG
    assert "monitor" in GG.READ_ONLY["trust"]
    assert "ignore" not in GG.READ_ONLY["trust"]


def test_the_monitor_ships_twice_identically():
    assert (CORE / "hooks" / "gk_trustwatch.py").read_bytes() == (IJ / "hooks" / "gk_trustwatch.py").read_bytes()


def test_the_monitor_never_writes_trust_grants_or_settings():
    src = (CORE / "hooks" / "gk_trustwatch.py").read_text(encoding="utf-8")
    assert "trust_write" not in src and "set_trusted" not in src and "atomic_write" not in src


# ---- the poll, board and health views --------------------------------------------------------------------------
def test_board_and_health_show_broken_first(projects):
    from interjector import board as B
    from interjector import health as HL
    omi = make_repo(projects / "omicron", owner=OTHER)
    make_repo(projects / "pi", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/omicron" % OTHER)
    res = TM.check(store={"o": record(omi, started=time.time())}, orchestrator="")
    assert [f["severity"] for f in res["findings"]] == [TM.BROKEN, TM.INFO]
    view = HL.folder_permissions(run=False)
    assert view["broken"] == 1 and view["checked"] == 2
    html = B._permissions_section(view)
    assert html.index("omicron") < html.index("informational") and "trust ignore" in html
    api = HL.api({"ran": time.time(), "findings": [], "folder_permissions": view}, ceiling_of=lambda f: None)
    assert api["ok"] is False and api["folder_permissions"]["broken"] == 1
    assert any("folder permissions" in line for line in HL.lines(dict(HL.view({"ran": time.time(), "folder_permissions": view}))))


def test_a_failed_monitor_keeps_what_the_poll_reported():
    from interjector import poll as P
    rows = [("trustmon|x|2026-01-01", "folder permissions: BROKEN x")]
    calls = iter([rows, None])
    t = P.Tick(resume=lambda: {}, queue=lambda: {}, owner=lambda: [], clock=lambda: NOW,
               trust=lambda: next(calls))
    state = {}
    assert t.poll(state) == ["folder permissions: BROKEN x"]
    assert t.poll(state) == [] and "trustmon|x|2026-01-01" in state["reported"]


# ---- review round 1: stale work, kept ages, cost, moved folders --------------------------------------------------
def test_a_stale_work_list_counts_no_items_but_keeps_the_project_broken(projects):
    sig = make_repo(projects / "sigma", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/sigma" % OTHER, 2, at=NOW - 5 * DAY)
    f = run({})["findings"][0]
    assert f["severity"] == TM.BROKEN and f["work"]["items"] == 0
    assert "work unknown: its work list is 5 days old" in f["text"] and "open work item" not in f["text"]
    assert sig


def test_a_missing_work_list_is_said_not_silent(projects):
    make_repo(projects / "tau", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    res = run({})
    assert res["work_list"] == "missing" and "no work list on this machine" in TM.summary_line(res)
    assert "work unknown: no work list" in res["findings"][0]["text"]


def test_a_project_missing_from_one_pass_keeps_its_age(projects):
    ups = make_repo(projects / "upsilon", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    work_items("%s/upsilon" % OTHER, at=NOW + 9 * DAY)
    state = {}
    run({"u": record(ups)}, state=state)
    gone = run({}, now=NOW + 2 * DAY, state=state, scan=False)      # a pass that did not see it (scan cut short)
    assert gone["findings"] == [] and gone["cleared"] == []          # not called fixed
    back = run({"u": record(ups, started=NOW + 8 * DAY)}, now=NOW + 8 * DAY, state=state, scan=False)
    assert back["findings"][0]["days"] == 9                          # the age carried on, not day 1


def test_an_unseen_finding_is_forgotten_after_two_weeks(projects):
    ups = make_repo(projects / "phi", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    state = {}
    run({"p": record(ups)}, state=state)
    run({}, now=NOW + 15 * DAY, state=state, scan=False)
    assert G.norm(ups) not in state["open"]


def test_the_scan_is_reused_within_the_hour_and_the_pass_is_timed(projects):
    make_repo(projects / "chi", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    state = {}
    first = run({}, state=state)
    make_repo(projects / "psi", owner=OTHER)                        # a new clone: seen at the next scan
    again = run({}, now=NOW + 600, state=state)
    assert again["scan_reused"] is True and again["checked"] == first["checked"] == 1
    later = run({}, now=NOW + TM.SCAN_EVERY_S + 1, state=state)
    assert later["scan_reused"] is False and later["checked"] == 2
    assert isinstance(later["took_s"], float)


def test_records_are_folded_once_per_pass(projects, monkeypatch):
    omg = make_repo(projects / "omega", owner=OTHER)
    grants_file([trusted_root(projects)])
    claude_trusts()
    calls = []
    real = TM.fold
    monkeypatch.setattr(TM, "fold", lambda f: calls.append(f) or real(f))
    store = {"r%d" % i: record(omg, name="n%d" % i) for i in range(30)}
    run(store, scan=False)
    assert len(calls) <= 32       # each record once in asked_map, one spelling once in known_projects; not per finding


def test_a_moved_project_folder_is_reported(projects):
    gone = projects / "moved-away"
    grants_file([trusted_root(projects)])
    claude_trusts()
    res = run({"m": record(gone)})
    f = res["findings"][0]
    assert f["kinds"] == ["folder-missing"] and f["severity"] == TM.BROKEN and "folder is gone" in f["text"]


def test_trust_ignore_on_a_worktree_marks_its_project(projects, monkeypatch):
    from gnomonkit_cmds import switches as SW
    main = make_repo(projects / "zz", owner=OTHER)
    wt = make_worktree(main, projects / "zz.worktrees" / "f1")
    monkeypatch.setattr(SW, "board_proof", lambda: True)
    args = type("A", (), {"folder": str(wt), "undo": False, "why": "", "from_board": True})()
    assert TC.cmd_ignore(args) == 0
    assert list(TM.load_ignores()) == [G.norm(main)]
