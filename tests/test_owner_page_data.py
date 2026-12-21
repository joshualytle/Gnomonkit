"""The owner page made from data each project's sessions own (#973): item files per project, a page rendered by
script with a generated summary, answers recorded on the item, checks told to the owning session, the one-time
import of a hand-made page, and the dispatch commands around it.

Synthetic data only: invented projects (alpha, beta), sessions, items and pages; every program is a stub.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "core"))

from interjector import drain as DR  # noqa: E402
from interjector import ownerpage as OP  # noqa: E402
from interjector import pagedata as PD  # noqa: E402

NOW = 1_900_000_000.0          # a fixed time in 2030
DAY = 86400.0


def item(sid, **kw):
    base = {"id": sid, "title": f"Title of {sid}", "group": "wanted", "where": "phone", "options": ["Yes", "No"],
            "body": PD.text_html(f"Body of {sid}.")}
    base.update(kw)
    return base


def two_projects(base):
    alpha, beta = [], []
    PD.add(alpha, [], item("a-broken", group="broken", rank=1, why="the build is red", ref="demo-org/alpha#4"), NOW)
    PD.add(alpha, [], item("a-later", group="optional"), NOW)
    PD.add(beta, alpha, item("b-block", group="blocks", rank=2, where="pc"), NOW)
    PD.add(beta, alpha, item("b-first", group="blocks", rank=1), NOW)
    PD.save_project("alpha", alpha, base)
    PD.save_project("beta", beta, base)
    return alpha, beta


def checked_digest(DG, noted):
    """A digest stub that refuses a level the real digest refuses."""
    def add(line, src, level="routine"):
        if level not in DG.LEVELS:
            raise ValueError(level)
        noted.append((line, level))
    return add


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "none.toml"))
    return tmp_path / "gk"


# ---- data edits ----------------------------------------------------------------------------------------------
def test_ids_are_unique_across_projects_and_never_reused(tmp_path):
    alpha, beta = two_projects(tmp_path)
    with pytest.raises(PD.PageError):
        PD.add([], alpha + beta, item("a-later"), NOW)                     # another project's id
    PD.close(alpha, "a-later", NOW, "done")
    with pytest.raises(PD.PageError):
        PD.add(alpha, beta, item("a-later"), NOW)                          # a closed id stays taken
    assert [i["number"] for i in alpha + beta] == [1, 2, 3, 4]
    assert all(i["confirmed"] == PD.iso(NOW) for i in alpha + beta)


def test_new_options_need_a_new_id_and_rewrite_closes_the_old_one(tmp_path):
    alpha, beta = two_projects(tmp_path)
    with pytest.raises(PD.PageError):
        PD.update(alpha, "a-later", {"options": ["Maybe"]}, NOW)
    PD.update(alpha, "a-later", {"title": "Reworded", "rank": 3}, NOW + 5)
    assert PD.find(alpha, "a-later")["title"] == "Reworded" and PD.find(alpha, "a-later")["updated"]
    new = PD.rewrite(alpha, beta, "a-later", {"options": ["Maybe"]}, NOW + 9)
    assert new["id"] == "a-later-r2" and new["options"] == ["Maybe"]
    assert PD.find(alpha, "a-later")["closed"]["via"] == "rewrite"
    with pytest.raises(PD.PageError):
        PD.update(alpha, "a-later", {"title": "x"}, NOW)                   # closed: not editable


def test_bad_values_are_refused():
    for bad in ({"group": "urgent"}, {"where": "desk"}, {"title": " "}, {"options": ["a|b"]}, {"id": "bad id"}):
        with pytest.raises(PD.PageError):
            PD.add([], [], item("x-1", **bad), NOW)


def test_a_broken_item_file_is_an_error_not_an_empty_project(tmp_path):
    (tmp_path / "alpha.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PD.PageError):
        PD.load_all(tmp_path)


# ---- render ---------------------------------------------------------------------------------------------------
def test_the_page_is_rendered_with_lists_groups_priority_and_a_generated_summary(tmp_path):
    alpha, beta = two_projects(tmp_path)
    page, digest, chk = PD.render(alpha + beta, {"page": dict(PD.DEFAULT_PAGE), "blocks": []}, NOW)
    parsed = OP.items(page)
    assert [i["id"] for i in parsed] == ["a-broken", "b-first", "a-later", "b-block"]   # phone list, then computer
    assert parsed[0]["ref"] == "demo-org/alpha#4" and parsed[0]["options"] == ["Yes", "No"]
    assert parsed[0]["title"] == "1. Title of a-broken"
    summary = re.search(r'<section id="answer".*?</section>', page, re.S).group(0)
    assert '<span data-count="all">4</span> items need you' in summary
    first = re.search(r"<strong>First</strong>.*?</ol>", summary, re.S).group(0)
    assert first.index("a-broken") < first.index("b-first") < first.index("b-block")   # broken, then by rank
    assert "the build is red" in first
    stamp = time.strftime("%d %b %Y %H:%M", time.localtime(NOW)).lstrip("0")
    assert f"Made from the projects' item files at {stamp}" in summary
    assert 'id="pc-list"' in page and page.index('id="phone-list"') < page.index('id="pc-list"')
    assert "{{" not in page and 'db.collection("answers")' in page


def test_a_pc_item_never_lands_in_the_phone_list(tmp_path):
    alpha, beta = two_projects(tmp_path)
    page = PD.render(alpha + beta, {"page": dict(PD.DEFAULT_PAGE), "blocks": []}, NOW)[0]
    phone = page[page.index('id="phone-list"'):page.index('id="pc-list"')]
    assert "b-block" not in phone and "b-block" in page[page.index('id="pc-list"'):]


def test_an_unchanged_page_is_not_rewritten_when_only_time_passes(tmp_path):
    alpha, beta = two_projects(tmp_path)
    cfg = {"page": dict(PD.DEFAULT_PAGE), "blocks": []}
    out = tmp_path / "page" / "index.html"
    assert PD.write(out, alpha + beta, cfg, NOW)["changed"]
    assert not PD.write(out, alpha + beta, cfg, NOW + 60)["changed"]
    PD.update(alpha, "a-later", {"title": "New words"}, NOW + 61)
    assert PD.write(out, alpha + beta, cfg, NOW + 62)["changed"]


def test_new_and_finished_items_are_listed_with_the_owners_words_and_the_time(tmp_path):
    alpha, beta = two_projects(tmp_path)
    PD.record_answer(alpha, "a-later", "Yes", "after lunch", "2030-03-17T10:00:00+00:00", now=NOW)
    PD.close(alpha, "a-later", NOW + 10, "built it", by="alpha:main")
    page = PD.render(alpha + beta, {"page": dict(PD.DEFAULT_PAGE), "blocks": []}, NOW + 20)[0]
    summary = re.search(r'<section id="answer".*?</section>', page, re.S).group(0)
    assert "Finished recently" in summary and "Yes \u2014 after lunch" in summary and "built it" in summary
    assert "New in the last day" in summary
    later = PD.render(alpha + beta, {"page": dict(PD.DEFAULT_PAGE), "blocks": []}, NOW + 5 * DAY)[0]
    assert "Finished recently" not in later and "New in the last day" not in later


# ---- answers ------------------------------------------------------------------------------------------------
def test_a_routed_answer_leaves_the_owners_lists_and_shows_with_the_session(tmp_path):
    alpha, beta = two_projects(tmp_path)
    PD.record_answer(beta, "b-first", "Yes", "go", "2030-03-17T10:00:00+00:00", routed_to="beta:main", now=NOW)
    page, _d, chk = PD.render(alpha + beta, {"page": dict(PD.DEFAULT_PAGE), "blocks": []}, NOW)
    assert "b-first" not in [i["id"] for i in OP.items(page)]
    summary = re.search(r'<section id="answer".*?</section>', page, re.S).group(0)
    assert "Answered, with the session" in summary and "Yes \u2014 go" in summary and "beta:main" in summary
    assert '<span data-count="all">3</span>' in summary
    # not closed by the session after the confirm limit: it is told
    chk = PD.checks(alpha + beta, dict(PD.DEFAULT_PAGE), NOW + 4 * DAY)
    assert any(sid == "b-first" and "close the item" in why for sid, why in chk["tell"]["beta"])


def test_an_answer_no_session_took_stays_marked_and_goes_to_the_orchestrator(tmp_path):
    alpha, beta = two_projects(tmp_path)
    PD.record_answer(alpha, "a-later", "No", "", "2030-03-17T10:00:00+00:00", now=NOW)
    page, _d, chk = PD.render(alpha + beta, {"page": dict(PD.DEFAULT_PAGE), "blocks": []}, NOW)
    assert "a-later" in [i["id"] for i in OP.items(page)]
    assert "has not reached a session yet" in page and "Answered, not passed on yet" in page
    assert chk["orchestrator"] and "a-later" in chk["orchestrator"][0]
    # the store's answer the drain read counts the same, even before it is recorded on the item
    chk = PD.checks(alpha + beta, dict(PD.DEFAULT_PAGE), NOW, answers={"a-broken": {"verdict": "Done", "at": ""}})
    assert any(f.startswith("You answered") for f in chk["flags"]["a-broken"])


def test_apply_answers_records_routed_and_held_in_the_owning_files(tmp_path):
    two_projects(tmp_path)
    got = PD.apply_answers([("b-first", "Yes", "", "", "beta:main"), ("a-later", "No", "", "", ""),
                            ("gone-1", "Yes", "", "", "x")], tmp_path, NOW)
    assert got == {"routed": ["b-first"], "held": ["a-later"], "missing": ["gone-1"]}
    assert PD.find(PD.load_project("beta", tmp_path), "b-first")["answer"]["routed_to"] == "beta:main"
    assert "routed_to" not in PD.find(PD.load_project("alpha", tmp_path), "a-later")["answer"]


# ---- checks told to the owning session ---------------------------------------------------------------------
def test_closed_work_items_unconfirmed_and_unattended_items_are_flagged(tmp_path):
    alpha, beta = two_projects(tmp_path)
    page_cfg = dict(PD.DEFAULT_PAGE)
    chk = PD.checks(alpha + beta, page_cfg, NOW + 4 * DAY, ref_states={"demo-org/alpha#4": "CLOSED"},
                    live_projects={"alpha"})
    tell_a = dict(chk["tell"]["alpha"])
    assert "a-broken" in tell_a and any("closed" in w for _s, w in chk["tell"]["alpha"])
    assert any("not confirmed since" in w for _s, w in chk["tell"]["beta"])
    assert any("Its work item demo-org/alpha#4 is closed" in f for f in chk["flags"]["a-broken"])
    assert any("No session is running for beta" in f for f in chk["flags"]["b-first"])
    assert not any("not confirmed" in f for f in chk["flags"].get("b-first", []))      # under stale_days: told only
    later = PD.checks(alpha + beta, page_cfg, NOW + 8 * DAY)
    assert any("Not confirmed by its session since" in f for f in later["flags"]["b-first"])
    PD.confirm(beta, "b-first", NOW + 8 * DAY)
    again = PD.checks(alpha + beta, page_cfg, NOW + 8 * DAY)
    assert "b-first" not in again["flags"]


def test_a_phone_item_that_reads_like_a_computer_step_is_warned():
    alpha = []
    PD.add(alpha, [], item("a-script", body=PD.text_html("Double-click `C:/x/run.cmd` in an administrator window.")),
           NOW)
    assert any("a-script" in w for w in PD.checks(alpha, dict(PD.DEFAULT_PAGE), NOW)["warnings"])
    PD.update(alpha, "a-script", {"phone_ok": True}, NOW)
    assert not PD.checks(alpha, dict(PD.DEFAULT_PAGE), NOW)["warnings"]


def test_work_item_states_are_read_in_one_query(tmp_path):
    alpha, beta = two_projects(tmp_path)
    PD.update(beta, "b-first", {"ref": "demo-org/beta#7"}, NOW)
    by = PD.refs_by_repo(alpha + beta)
    q = PD.graphql_states(by)
    assert q.count("repository(") == 2 and "n4: issueOrPullRequest(number: 4)" in q
    reply = {"data": {"r0": {"n4": {"state": "CLOSED"}}, "r1": {"n7": {"state": "OPEN"}}}}
    assert PD.states_from_graphql(by, reply) == {"demo-org/alpha#4": "CLOSED", "demo-org/beta#7": "OPEN"}


def test_the_now_list_follows_the_sessions_priorities():
    rows = [item("x", group="wanted", rank=1, project="p"), item("y", group="blocks", rank=5, project="p"),
            item("z", group="blocks", rank=2, project="q"),
            item("w", group="broken", rank=9, project="q", answer={"verdict": "Yes", "routed_to": "q:main"})]
    assert [i["id"] for i in PD.now_list(rows)] == ["z", "y", "x"]


# ---- import --------------------------------------------------------------------------------------------------
HAND = """<!DOCTYPE html><html><head><title>Needs you (demo)</title></head><body>
<header><h1>Needs you, 3 March</h1></header><main><div>
  <section id="answer"><h2>The answer</h2><p>Updated 3 March: hand-written prose.</p></section>
  <h2 id="focus-list">Tonight and Alpha: <span data-count="group">2</span> items</h2>
  <p class="meta">Alpha first.</p>
  <section id="al-one-1" data-ask="Yes|No">
    <h2>11. Alpha: the first question</h2>
    <p class="meta"><strong>Tonight</strong> &middot; at the computer &middot; project Alpha</p>
    <p>Body one.</p>
    <p class="meta">demo-org/alpha#11</p>
  </section>
  <section id="al-two-2" data-ask="A|B|Question">
    <h2>12. Alpha: the second</h2>
    <p class="meta"><strong>Wanted</strong> &middot; phone &middot; project Alpha</p>
    <ol><li>step</li></ol>
  </section>
  <h2 id="phone-list">On the phone: <span data-count="group">1</span> items</h2>
  <p class="meta">Phone things.</p>
  <h3>Broken (<span data-count="group">1</span>)</h3>
  <section id="be-three" data-ask="Done">
    <h2>13. Beta is broken</h2>
    <p>No meta line here.</p>
  </section>
  <h2 id="pc-list">At the computer: <span data-count="group">1</span> items</h2>
  <section id="run-block"><h2>One file runs the steps</h2><p>Fixed text.</p></section>
  <h3>Optional, when you have time (<span data-count="group">1</span>)</h3>
  <section id="be-four" data-ask="Done|Later">
    <h2>14. Beta at the computer</h2>
    <p class="meta"><strong>Soon</strong> &middot; PC</p>
  </section>
  <section id="parked"><h2>Parked</h2></section>
</div></main></body></html>"""

MAP = {"names": {"Alpha": "alpha"}, "prefixes": {"be-": "beta"}}


def test_import_keeps_every_item_option_and_count(tmp_path):
    got = PD.import_page(HAND, NOW, MAP)
    assert got["unassigned"] == [] and {p: len(v) for p, v in got["items"].items()} == {"alpha": 2, "beta": 2}
    a1 = got["items"]["alpha"][0]
    assert (a1["number"], a1["title"], a1["where"], a1["group"], a1["focus"]) == \
        (11, "Alpha: the first question", "pc", "blocks", True)
    b3, b4 = got["items"]["beta"]
    assert (b3["group"], b3["where"], b4["group"], b4["where"]) == ("broken", "phone", "optional", "pc")
    assert [(b["id"], b["list"]) for b in got["blocks"]] == [("run-block", "pc"), ("parked", "end")]
    assert got["page"]["focus_title"] == "Tonight and Alpha" and got["page"]["heading"] == "Needs you"
    for p, items in got["items"].items():
        PD.save_project(p, items, tmp_path / "items")
    out = tmp_path / "page" / "index.html"
    PD.save_page(out, {"page": got["page"], "blocks": got["blocks"]})
    PD.write(out, PD.load_all(tmp_path / "items"), PD.load_page(out), NOW)
    new = out.read_text(encoding="utf-8")
    cmp = PD.compare(HAND, new)
    assert cmp["items"] == [4, 4] and not (cmp["missing"] or cmp["extra"] or cmp["title_differs"]
                                           or cmp["options_differ"])
    assert cmp["counts"][1] == {"focus-list": 2, "phone-list": 1, "pc-list": 1}
    assert "hand-written prose" not in new and "Fixed text." in new and "Body one." in new
    assert "New in the last day" not in new                     # imported items are not news


def test_import_names_items_without_a_project():
    got = PD.import_page(HAND, NOW, {"names": {"Alpha": "alpha"}})
    assert got["unassigned"] == ["be-three", "be-four"] and "beta" not in got["items"]


# ---- the dashboard's JSON -----------------------------------------------------------------------------------
def test_needs_you_gives_the_contract_shape(tmp_path):
    alpha, beta = two_projects(tmp_path)
    PD.record_answer(beta, "b-block", "Yes", "go", "2030-03-17T10:00:00+00:00", routed_to="beta:main", now=NOW)
    PD.record_answer(alpha, "a-later", "No", "", "2030-03-17T10:00:00+00:00", now=NOW)
    PD.close(beta, "b-first", NOW, "built it", by="beta:main")
    d = PD.needs_you(alpha + beta, {"page": dict(PD.DEFAULT_PAGE), "blocks": []}, NOW + 10,
                     ref_states={"demo-org/alpha#4": "OPEN"}, live_projects={"alpha"})
    assert d["v"] == 1 and set(d) == {"v", "generated_at", "counts", "items", "answered", "finished", "settings"}
    assert [i["id"] for i in d["items"]] == ["a-broken", "a-later"]
    first = d["items"][0]
    assert set(first) == {"id", "number", "title", "project", "ref", "ref_url", "group", "rank", "why", "where",
                          "focus", "options", "steps", "body_html", "body_text", "owner", "added", "confirmed",
                          "state", "answer", "flags"}
    assert first["ref_url"] == "https://github.com/demo-org/alpha/issues/4" and first["body_text"] == \
        "Body of a-broken." and first["state"] == "open" and first["answer"] is None
    held = d["items"][1]
    assert held["state"] == "held" and held["answer"]["verdict"] == "No"
    assert d["answered"][0]["id"] == "b-block" and d["answered"][0]["routed_to"] == "beta:main"
    assert d["answered"][0]["answer"] == {"verdict": "Yes", "note": "go", "at": "2030-03-17T10:00:00+00:00"}
    assert d["finished"][0]["id"] == "b-first" and d["finished"][0]["closed"]["note"] == "built it"
    assert d["counts"] == {"total": 2, "by_group": {"broken": 1, "blocks": 0, "wanted": 0, "optional": 1},
                           "by_where": {"phone": 2, "pc": 0}, "answered": 1, "held": 1}
    assert set(d["settings"]) == {"focus_title", "focus_projects", "confirm_days", "stale_days"}
    json.dumps(d)                                                       # plain JSON all the way down


def test_needs_you_is_none_without_item_files(tmp_path):
    assert PD.needs_you_saved(tmp_path / "page" / "index.html", tmp_path / "none") is None


# ---- the drain while the published page still runs -------------------------------------------------------
PAGE = """<html><body><main>
<section id="b-first" data-ask="Yes|No"><h2>4. Title of b-first</h2></section>
<section id="a-later" data-ask="Yes|No"><h2>2. Title of a-later</h2></section>
</main></body></html>"""


class Relay:
    def __init__(self, unread):
        self.calls, self.unread = [], unread

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[0] == "tick":
            return 0, json.dumps({"ok": True, "write_db": [], "dashboard_unread": self.unread, "action_needed": []})
        return 0, json.dumps({"ok": True, "merged": 0})


def test_the_drain_records_page_answers_on_the_items(tmp_path):
    base = tmp_path / "items"
    two_projects(base)
    page = tmp_path / "page" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text(PAGE, encoding="utf-8")
    delivered = []

    def model(prompt, tools):
        if "db_list" in prompt:
            return json.dumps({"written": [], "skipped": [], "errors": [], "docs": [
                {"id": "b-first", "data": {"section": "b-first", "verdict": "Yes", "note": "go", "at": "t1"}},
                {"id": "a-later", "data": {"section": "a-later", "verdict": "No", "at": "t2"}}]})
        return json.dumps({"published": "v-9", "error": ""})

    def deliver(it, text):
        delivered.append((it, text))
        return "beta:main" if it["project"] == "beta" else None
    res = DR.Drain(Relay(["b-first", "a-later"]), model, deliver, page, "art-1", clock=lambda: NOW,
                   items_base=base).run()
    assert delivered[0][0]["project"] == "beta" and delivered[0][0]["title"] == "4. Title of b-first"
    assert res["routed"] == [{"id": "b-first", "to": "beta:main"}]
    assert res["recorded"] == ["b-first", "a-later"]          # what the item files took: routed and held
    assert res["left"] == ["page answer a-later has no session to take it"]
    b = PD.find(PD.load_project("beta", base), "b-first")
    assert b["answer"]["routed_to"] == "beta:main" and not b.get("closed")      # the session closes it
    assert "routed_to" not in PD.find(PD.load_project("alpha", base), "a-later")["answer"]
    text = page.read_text(encoding="utf-8")                                     # the published copy still loses it
    assert "b-first" not in text and "a-later" in text and res["published"] == "v-9"
    assert json.loads(PD.answers_path(page).read_text(encoding="utf-8"))["a-later"]["verdict"] == "No"


# ---- dispatch commands -----------------------------------------------------------------------------------------
@pytest.fixture
def D(home, monkeypatch):
    for v in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "GNOMONKIT_DISPATCH_DRAIN_RELAY",
              "GNOMONKIT_DISPATCH_ROUTINE_RUNNER", "GNOMONKIT_DISPATCH_OWNER_PAGE_ARTIFACT",
              "GNOMONKIT_DISPATCH_OWNER_PAGE_HTML", "GNOMONKIT_BOARD_ACTION"):
        monkeypatch.delenv(v, raising=False)
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "dispatch_owner_page_data", ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.B, "fetch_agents", lambda *a, **k: ([], None))
    monkeypatch.setattr(mod, "caller_record", lambda entries=None: (None, None))
    monkeypatch.setattr(mod.GR, "audit_append", lambda row: None)
    return mod


def in_project(monkeypatch, tmp_path, name):
    folder = tmp_path / "work" / name
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(folder)
    return folder


def as_sub(D, monkeypatch, tmp_path, name):
    """A dispatched session of project `name`: an agent, with its dispatch record."""
    folder = in_project(monkeypatch, tmp_path, name)
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "sub")
    monkeypatch.setattr(D, "restricted_caller", lambda: True)
    monkeypatch.setattr(D, "caller_record", lambda entries=None: ("k", {"project": str(folder)}))


def as_owner(D, monkeypatch):
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "owner")
    monkeypatch.setattr(D, "restricted_caller", lambda: False)
    monkeypatch.setattr(D, "caller_record", lambda entries=None: (None, None))


def test_a_session_adds_updates_and_closes_only_its_own_projects_items(D, monkeypatch, tmp_path, home, capsys):
    as_sub(D, monkeypatch, tmp_path, "alpha")
    run = lambda *a: D.cmd_items(D.parser().parse_args(["items", *a]))  # noqa: E731
    with pytest.raises(D.Refused):
        run("add", "a-ask", "--title", "No work item")                       # a work item is required
    with pytest.raises(D.Refused):
        run("add", "a-ask", "--title", "Bad ref", "--ref", "alpha#5")
    assert run("add", "a-ask", "--title", "Pick one", "--group", "blocks", "--rank", "1", "--why", "it blocks x",
               "--where", "phone", "--option", "Yes", "--option", "No", "--body", "Some **words**.",
               "--step", "Open it", "--ref", "demo-org/alpha#5") == 0
    it = PD.load_project("alpha")[0]
    assert it["project"] == "alpha" and it["options"] == ["Yes", "No"] and "<strong>words</strong>" in it["body"]
    assert it["ref"] == "demo-org/alpha#5" and it["why"] == "it blocks x"
    with pytest.raises(D.Refused):
        run("add", "b-ask", "--title", "x", "--ref", "demo-org/beta#1", "--project", "beta")   # another project's
    assert run("update", "a-ask", "--rank", "2") == 0 and PD.load_project("alpha")[0]["rank"] == 2
    with pytest.raises(D.Refused):
        run("confirm")                                                            # an id, or --all
    assert run("confirm", "--all") == 0 and run("confirm", "a-ask") == 0
    with pytest.raises(D.Refused):
        run("close", "a-ask")                                                     # needs --note
    assert run("close", "a-ask", "--note", "done in PR 3") == 0
    assert PD.load_project("alpha")[0]["closed"]["note"] == "done in PR 3"
    as_owner(D, monkeypatch)
    assert run("add", "b-ask", "--title", "x", "--ref", "demo-org/beta#1", "--project", "beta") == 0   # the owner may
    capsys.readouterr()
    assert run("list", "--all") == 0 and "b-ask" in capsys.readouterr().out


def test_add_with_file_files_the_work_item_through_the_owner_queue(D, monkeypatch, tmp_path, home):
    as_sub(D, monkeypatch, tmp_path, "alpha")
    calls = []

    def core(folder, *argv, timeout=0):
        calls.append(argv)
        return 0, "filed demo-org/alpha#77 for the owner\n", ""
    monkeypatch.setattr(D.OQ, "run_core", core)
    assert D.cmd_items(D.parser().parse_args(["items", "add", "a-new", "--title", "Sign in", "--where", "pc",
                                              "--file"])) == 0
    assert calls[0][:3] == ("owner", "file", "--title") and "--where" in calls[0] and "pc" in calls[0]
    assert PD.load_project("alpha")[0]["ref"] == "demo-org/alpha#77"
    monkeypatch.setattr(D.OQ, "run_core", lambda folder, *a, timeout=0: (2, "", "rate limit"))
    with pytest.raises(D.Refused):
        D.cmd_items(D.parser().parse_args(["items", "add", "a-two", "--title", "x", "--file"]))
    assert len(PD.load_project("alpha")) == 1


def test_the_caller_project_comes_from_its_dispatch_record(D, monkeypatch, tmp_path):
    in_project(monkeypatch, tmp_path, "inner-repo.worktrees")
    monkeypatch.setattr(D, "caller_record", lambda entries=None: ("k", {"project": str(tmp_path / "outer")}))
    assert D._my_project([]) == "outer"


def test_items_answer_from_the_board_routes_with_no_model_call(D, monkeypatch, home, tmp_path, capsys):
    two_projects(PD.items_dir())
    got = []
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: got.append((it, text)) or "beta:main")
    monkeypatch.setattr(D, "_routine_model", lambda: (_ for _ in ()).throw(AssertionError("no model call")))
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "sub")
    monkeypatch.setattr(D, "restricted_caller", lambda: True)
    f = tmp_path / "answer.txt"
    f.write_text(json.dumps({"verdict": "Yes", "note": "after lunch"}), encoding="utf-8")
    argv = ["items", "answer", "b-first", "--json", "--text-file", str(f)]
    with pytest.raises(D.Refused):
        D.cmd_items(D.parser().parse_args(argv))                          # a session cannot answer for the owner
    monkeypatch.setattr(D.GR, "board_proven", lambda env=None: True)
    capsys.readouterr()
    assert D.cmd_items(D.parser().parse_args(argv)) == 0
    assert json.loads(capsys.readouterr().out) == {"id": "b-first", "state": "routed", "to": "beta:main"}
    assert "Answer: Yes" in got[0][1] and "Note: after lunch" in got[0][1] and "on the dashboard" in got[0][1]
    assert PD.find(PD.load_project("beta"), "b-first")["answer"]["routed_to"] == "beta:main"
    from interjector import digest as DG
    noted = []
    monkeypatch.setattr(DG, "add", checked_digest(DG, noted))
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: None)
    assert D.cmd_items(D.parser().parse_args(["items", "answer", "a-later", "--verdict", "No", "--json"])) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "held" and noted[0][1] == "blocked"
    with pytest.raises(D.Refused):
        D.cmd_items(D.parser().parse_args(["items", "answer", "gone-1", "--verdict", "No"]))


def test_the_board_forwards_item_answers_with_the_words_in_a_file(home):
    from interjector import boardserver as BS
    kind, argv = BS.build("item-answer", {"id": "b-first", "verdict": "Yes", "note": "go"})
    assert kind == "dispatch" and argv[:4] == ["items", "answer", "b-first", "--json"]
    path = argv[argv.index("--text-file") + 1]
    assert json.loads(Path(path).read_text(encoding="utf-8")) == {"verdict": "Yes", "note": "go"}
    assert "Yes" not in argv and "go" not in argv
    for bad in ({"id": "-x", "verdict": "Yes"}, {"id": "b-first"}, {"id": "b-first", "verdict": "x" * 501},
                {"id": "b first", "verdict": "Yes"}, {"id": "b-first", "verdict": "Yes", "note": 5}):
        with pytest.raises(BS.BadRequest):
            BS.build("item-answer", bad)


def test_answers_close_records_the_answer_on_the_item(D, monkeypatch, home):
    two_projects(PD.items_dir())
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "orchestrator")
    got = []
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: got.append((it, text)) or "beta:main")
    args = D.parser().parse_args(["answers", "close", "b-first", "--text", "yes please", "--no-publish"])
    assert D.cmd_answers(args) == 0
    assert got[0][0]["project"] == "beta" and "Answer: yes please" in got[0][1]
    rec = PD.find(PD.load_project("beta"), "b-first")
    assert rec["answer"]["verdict"] == "yes please" and rec["answer"]["routed_to"] == "beta:main"


def test_route_page_records_routed_and_held_answers(D, monkeypatch, home, tmp_path):
    two_projects(PD.items_dir())
    page = home / "dispatch" / "owner-page" / "index.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(PAGE, encoding="utf-8")
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "orchestrator")
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: None if it["id"] == "a-later"
                        else "x:main")
    f = tmp_path / "answers.json"
    f.write_text(json.dumps([{"section": "b-first", "verdict": "Yes"}, {"section": "a-later", "verdict": "No"}]),
                 encoding="utf-8")
    assert D.cmd_answers(D.parser().parse_args(["answers", "route-page", "--batch-file", str(f)])) == 1
    assert PD.find(PD.load_project("beta"), "b-first")["answer"]["routed_to"] == "x:main"
    assert "routed_to" not in PD.find(PD.load_project("alpha"), "a-later")["answer"]
    text = page.read_text(encoding="utf-8")
    assert "b-first" not in text and "a-later" in text


def test_the_daily_check_closes_tells_and_finds_owner_steps_without_items(D, monkeypatch, home):
    alpha, beta = two_projects(PD.items_dir())
    for it in alpha + beta:
        it["confirmed"] = PD.iso(time.time() - 5 * DAY)
    PD.save_project("alpha", alpha)
    PD.save_project("beta", beta)
    monkeypatch.setattr(D, "_page_sessions", lambda entries: [
        {"id": "s-a", "name": "alpha:main", "project": "alpha", "role": D.R.PRIMARY, "live": True}])
    sent = []
    from interjector import relay
    monkeypatch.setattr(relay, "send", lambda sid, text, by, entries=None: sent.append((sid, text)) or None)
    from interjector import digest as DG
    noted = []
    monkeypatch.setattr(DG, "add", lambda line, src, level="routine": noted.append(line))
    monkeypatch.setattr(D, "_page_check_refs", lambda items: {"demo-org/alpha#4": "CLOSED:COMPLETED"})
    monkeypatch.setattr(D, "_page_owner_queue", lambda: [{"ref": "demo-org/alpha#9"}, {"ref": "demo-org/alpha#4"}])
    args = D.parser().parse_args(["page", "check", "--json"])
    assert D.cmd_page(args) == 0
    a = PD.find(PD.load_project("alpha"), "a-broken")
    assert a["closed"]["via"] == "check" and "demo-org/alpha#4" in a["closed"]["note"]
    assert len(sent) == 1 and sent[0][0] == "s-a"
    assert "closed by the hourly check" in sent[0][1] and "a-later" in sent[0][1] and "items confirm" in sent[0][1]
    assert "demo-org/alpha#9 waits on the owner but has no dashboard item" in sent[0][1]   # a step with no item
    assert "demo-org/alpha#4 waits" in sent[0][1]                  # its item is closed now: an open step needs one
    assert any("beta has" in n for n in noted)                    # no running primary: the digest
    assert D.cmd_page(args) == 0 and len(sent) == 1               # told once a day


def test_the_dry_run_check_changes_nothing(D, monkeypatch, home):
    two_projects(PD.items_dir())
    monkeypatch.setattr(D, "_page_check_refs", lambda items: {"demo-org/alpha#4": "CLOSED:COMPLETED"})
    monkeypatch.setattr(D, "_page_owner_queue", lambda: [])
    res = D._page_check([], dry_run=True)
    assert res["closed"] == [] and not PD.find(PD.load_project("alpha"), "a-broken").get("closed")


def test_page_now_prints_the_short_list(D, monkeypatch, home, capsys):
    two_projects(PD.items_dir())
    assert D.cmd_page(D.parser().parse_args(["page", "now", "--limit", "2"])) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("1. 1. Title of a-broken (alpha, broken") and len(out) == 2


def test_page_render_writes_the_export_never_the_published_copy(D, monkeypatch, home):
    two_projects(PD.items_dir())
    page = home / "dispatch" / "owner-page" / "index.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(PAGE, encoding="utf-8")
    assert D.cmd_page(D.parser().parse_args(["page", "render"])) == 0
    assert page.read_text(encoding="utf-8") == PAGE
    assert "a-broken" in PD.export_path(page).read_text(encoding="utf-8")


def test_page_import_is_refused_for_a_sub_and_previews_for_the_owner(D, monkeypatch, home, tmp_path, capsys):
    src = tmp_path / "hand.html"
    src.write_text(HAND, encoding="utf-8")
    m = tmp_path / "map.json"
    m.write_text(json.dumps(MAP), encoding="utf-8")
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "sub")
    with pytest.raises(D.Refused):
        D.cmd_page(D.parser().parse_args(["page", "import", "--source", str(src), "--map", str(m)]))
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "owner")
    assert D.cmd_page(D.parser().parse_args(["page", "import", "--source", str(src), "--map", str(m)])) == 0
    assert "would import 4 items" in capsys.readouterr().out and not PD.projects()
    out = tmp_path / "trial" / "index.html"
    assert D.cmd_page(D.parser().parse_args(["page", "import", "--source", str(src), "--map", str(m),
                                             "--items-dir", str(tmp_path / "trial-items"), "--out", str(out)])) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["compare"]["missing"] == [] and out.is_file() and got["without_work_item"] == ["al-two-2", "be-four",
                                                                                              "be-three"]


def test_the_poll_starts_the_check_once_an_hour_only_with_item_files(D, monkeypatch, home):
    started = []
    monkeypatch.setattr(D.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    assert not D._poll_page_check(NOW)
    two_projects(PD.items_dir())
    assert D._poll_page_check(time.time()) and started[0][-2:] == ["page", "check"]
    assert not D._poll_page_check(time.time() + 60)


def test_done_warns_about_items_the_session_has_not_kept_current(D, home):
    alpha, beta = two_projects(PD.items_dir())
    assert D._done_items_warning("/work/alpha") == ""
    for it in alpha:
        it["confirmed"] = PD.iso(time.time() - 4 * DAY)
    PD.record_answer(alpha, "a-later", "Yes", "", "", routed_to="alpha:main", now=time.time())
    PD.save_project("alpha", alpha)
    w = D._done_items_warning("/work/alpha.worktrees/feature")
    assert "not confirmed lately (a-broken)" in w and "answered by the owner and not closed (a-later)" in w


def test_every_dispatched_brief_says_owner_asks_are_the_sessions_own(D):
    note = D.owner_items_note()
    assert "items add" in note and "--ref" in note and "items close" in note


def test_the_board_states_the_plan_as_used_with_its_reset():
    from interjector import board as B
    wk = {"week": {"source": "plan window", "end": "2030-03-20T09:00:00Z"}, "picks": [], "verdict": "fits",
          "plan": {"used_pct": 42.0, "left_pct": 58.0, "resets_at": "2030-03-20T09:00:00Z"}, "total": {}}
    html_out = B._week_section(wk, False)
    assert "42% of the plan used this window, resets" in html_out or "42.0% of the plan used" in html_out
    assert "of the plan left" not in html_out


def test_core_week_json_carries_the_reset_time():
    from gnomonkit_cmds import _roadmap as RM

    class Alloc:
        ok = False
    wk = {"used_pct": 42.0, "end": 1_900_000_000.0}
    import pytest as _pt
    mp = _pt.MonkeyPatch()
    mp.setattr(RM, "_weekly_reset", lambda: None)          # not this machine's plan file
    try:
        p = RM.plan_left(wk, Alloc())
        none = RM.plan_left({"used_pct": None, "end": 1.0}, Alloc())["resets_at"]
    finally:
        mp.undo()
    assert none is None
    assert p["used_pct"] == 42.0 and p["left_pct"] == 58.0 and p["resets_at"] == "2030-03-17T17:46:40Z"


# ---- review 1 of #1000: each must-fix has a test that failed before its fix -------------------------------------
def test_two_writers_on_one_project_never_lose_each_others_changes(tmp_path):
    """Must-fix 1: an answer recorded while a session's slow edit runs survives that edit's save."""
    import threading
    two_projects(tmp_path)
    started = threading.Event()

    def slow_edit(items):
        started.set()
        time.sleep(0.4)                                 # a session's edit, mid read-modify-write
        PD.find(items, "a-broken")["rank"] = 7
    t = threading.Thread(target=lambda: PD.edit_project("alpha", slow_edit, tmp_path))
    t.start()
    started.wait(5)
    got = PD.apply_answers([("a-later", "Yes", "", "", "alpha:main")], tmp_path, NOW)   # the owner taps meanwhile
    t.join(5)
    items = PD.load_project("alpha", tmp_path)
    assert got["routed"] == ["a-later"]
    assert PD.find(items, "a-broken")["rank"] == 7 and PD.find(items, "a-later")["answer"]["verdict"] == "Yes"


def test_a_held_lock_makes_the_next_writer_wait_then_refuse(tmp_path):
    two_projects(tmp_path)
    with PD.locked("alpha", tmp_path):
        with pytest.raises(PD.PageError):
            with PD.locked("alpha", tmp_path, wait_s=0.2):
                pass
    with PD.locked("alpha", tmp_path, wait_s=0.2):      # released: free again
        pass


def test_items_answer_records_before_it_delivers_and_a_failed_delivery_keeps_it(D, monkeypatch, home):
    """Must-fix 2: the answer is on the item (held) before the session gets it; a delivery that fails leaves it
    held, not lost; one other project's broken file does not stop it."""
    two_projects(PD.items_dir())
    as_owner(D, monkeypatch)
    PD.project_file("gamma").write_text("{not json", encoding="utf-8")
    seen = []

    def deliver(entries):
        def go(it, text):
            seen.append(PD.find(PD.load_project("beta"), "b-first")["answer"])
            raise RuntimeError("relay down")
        return go
    monkeypatch.setattr(D, "_page_deliver", deliver)
    with pytest.raises(RuntimeError):
        D.cmd_items(D.parser().parse_args(["items", "answer", "b-first", "--verdict", "Yes"]))
    assert seen and seen[0]["verdict"] == "Yes" and "routed_to" not in seen[0]
    kept = PD.find(PD.load_project("beta"), "b-first")["answer"]
    assert kept["verdict"] == "Yes" and kept["via"] == "terminal" and "routed_to" not in kept


def test_the_same_answer_twice_is_sent_once(D, monkeypatch, home, capsys):
    """Nice-to-have 14: a double tap or a phone retry does not deliver the words twice."""
    two_projects(PD.items_dir())
    as_owner(D, monkeypatch)
    sent = []
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: sent.append(text) or "beta:main")
    argv = ["items", "answer", "b-first", "--verdict", "Yes", "--json"]
    assert D.cmd_items(D.parser().parse_args(argv)) == 0 and D.cmd_items(D.parser().parse_args(argv)) == 0
    states = [json.loads(line)["state"] for line in capsys.readouterr().out.splitlines()]
    assert states == ["routed", "already"] and len(sent) == 1
    assert D.cmd_items(D.parser().parse_args(["items", "answer", "b-first", "--verdict", "No"])) == 0
    assert len(sent) == 2                                   # different words are a new answer


def test_the_check_closes_only_done_work_items_and_never_from_saved_states(D, monkeypatch, home, capsys):
    """Must-fix 3: closed as not planned (or a pull request closed unmerged) is flagged, not closed; a GitHub
    failure closes nothing, even when the saved states say closed, and says it could not read them."""
    two_projects(PD.items_dir())
    monkeypatch.setattr(D, "_page_owner_queue", lambda: [])
    monkeypatch.setattr(D, "_page_check_refs", lambda items: {"demo-org/alpha#4": "CLOSED:NOT_PLANNED"})
    res = D._page_check([])
    assert res["closed"] == [] and not PD.find(PD.load_project("alpha"), "a-broken").get("closed")
    assert any("closed as not planned" in why for _sid, why in res["checks"]["tell"]["alpha"])
    page, _ = D._page_paths()
    PD._write(PD.ref_states_path(page), {"demo-org/alpha#4": "CLOSED:COMPLETED"})
    monkeypatch.setattr(D, "_page_check_refs", lambda items: None)          # GitHub cannot be read
    res = D._page_check([])
    assert res["states_read"] is False and res["closed"] == []
    assert not PD.find(PD.load_project("alpha"), "a-broken").get("closed")
    capsys.readouterr()
    assert D.cmd_page(D.parser().parse_args(["page", "check", "--json"])) == 0
    assert json.loads(capsys.readouterr().out)["states_read"] is False


def test_issue_states_carry_their_reason():
    by_repo = {"demo-org/alpha": {4, 5}, "demo-org/beta": {6}}
    q = PD.graphql_states(by_repo)
    assert "stateReason" in q
    reply = {"data": {"r0": {"n4": {"state": "CLOSED", "stateReason": "COMPLETED"},
                             "n5": {"state": "CLOSED", "stateReason": "NOT_PLANNED"}},
                      "r1": {"n6": {"state": "CLOSED"}}}}
    st = PD.states_from_graphql(by_repo, reply)
    assert st == {"demo-org/alpha#4": "CLOSED:COMPLETED", "demo-org/alpha#5": "CLOSED:NOT_PLANNED",
                  "demo-org/beta#6": "CLOSED"}
    assert PD.ref_done(st["demo-org/alpha#4"]) and PD.ref_done("MERGED")
    assert not PD.ref_done(st["demo-org/alpha#5"]) and not PD.ref_done("CLOSED")
    assert PD.ref_finished("CLOSED") and PD.state_words("CLOSED:NOT_PLANNED") == "closed as not planned"


def test_a_session_with_no_dispatch_record_cannot_write_items(D, monkeypatch, tmp_path, home):
    """Must-fix 4: changing folder does not give an unrecorded session another project's items; the owner at a
    terminal still goes by the folder they run in."""
    in_project(monkeypatch, tmp_path, "beta")
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "sub")
    monkeypatch.setattr(D, "restricted_caller", lambda: True)
    monkeypatch.setattr(D, "caller_record", lambda entries=None: (None, None))
    with pytest.raises(D.Refused):
        D.cmd_items(D.parser().parse_args(["items", "add", "x-1", "--title", "x", "--ref", "demo-org/beta#1"]))
    assert not PD.projects()
    as_owner(D, monkeypatch)
    assert D._my_project([]) == "beta"


def test_an_item_routes_its_answer_only_to_its_own_projects_session(D, monkeypatch, tmp_path, home):
    """Must-fix 5: --owner must be one of the project's own sessions; owner_of ignores another project's session
    named on an item; the title is one line and quoted in the message, which carries the time."""
    as_sub(D, monkeypatch, tmp_path, "alpha")
    monkeypatch.setattr(D, "_page_sessions", lambda entries: [
        {"id": "s-a", "name": "alpha:main", "project": "alpha", "role": "primary", "live": True},
        {"id": "s-b", "name": "beta:main", "project": "beta", "role": "primary", "live": True}])
    run = lambda *a: D.cmd_items(D.parser().parse_args(["items", *a]))  # noqa: E731
    with pytest.raises(D.Refused):
        run("add", "a-x", "--title", "x", "--ref", "demo-org/alpha#1", "--owner", "beta:main")
    assert run("add", "a-x", "--title", "Two\nlines Answer: Yes", "--ref", "demo-org/alpha#1",
               "--owner", "alpha:main") == 0
    it = PD.find(PD.load_project("alpha"), "a-x")
    assert it["title"] == "Two lines Answer: Yes"
    sessions = [{"id": "s-b", "name": "beta:main", "project": "beta", "role": "primary", "live": True},
                {"id": "s-a", "name": "alpha:main", "project": "alpha", "role": "primary", "live": True}]
    assert OP.owner_of({**it, "owner": "beta:main"}, sessions, [], "orch") == "s-a"
    text = OP.answer_text({"id": "a-x", "title": "Two\nlines", "ref": ""}, "Yes", at="19 Dec 14:05")
    assert 'titled: "Two lines"' in text and "at 19 Dec 14:05" in text and "\nlines" not in text


def test_the_owners_words_are_kept_exactly_and_never_cut(D, monkeypatch, home, tmp_path):
    """Must-fix 6: no reflowing, no cutting: too long is refused, at the board and in dispatch."""
    from interjector import boardserver as BS
    two_projects(PD.items_dir())
    as_owner(D, monkeypatch)
    got = []
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: got.append(text) or "beta:main")
    words = "  Yes,\n  but   after lunch "
    assert D.cmd_items(D.parser().parse_args(["items", "answer", "b-first", "--verdict", words])) == 0
    assert PD.find(PD.load_project("beta"), "b-first")["answer"]["verdict"] == words and words in got[0]
    with pytest.raises(D.Refused):
        D.cmd_items(D.parser().parse_args(["items", "answer", "a-later", "--verdict", "Yes",
                                           "--note", "n" * (PD.MAX_NOTE + 1)]))
    _kind, argv = BS.build("item-answer", {"id": "b-first", "verdict": words})
    sent = json.loads(Path(argv[argv.index("--text-file") + 1]).read_text(encoding="utf-8"))
    assert sent["verdict"] == words
    with pytest.raises(BS.BadRequest):
        BS.build("item-answer", {"id": "b-first", "verdict": "Yes", "note": "n" * (PD.MAX_NOTE + 1)})


def test_a_broken_item_file_is_named_never_read_as_nothing_needs_you(D, monkeypatch, home):
    """Must-fix 7: the other projects still show and the broken file is named; done says so; items that are not
    objects and newer-format files are refused, not read."""
    two_projects(PD.items_dir())
    PD.project_file("gamma").write_text("{not json", encoding="utf-8")
    ny = PD.needs_you_saved(now=NOW)
    assert ny["errors"] and "gamma" in ny["errors"][0] and {i["id"] for i in ny["items"]} >= {"a-broken", "b-first"}
    assert "cannot be read" in D._done_items_warning("/work/gamma")
    PD.project_file("delta").write_text(json.dumps({"version": 1, "items": ["x"]}), encoding="utf-8")
    with pytest.raises(PD.PageError):
        PD.load_project("delta")
    PD.project_file("delta").write_text(json.dumps({"version": 2, "items": []}), encoding="utf-8")
    with pytest.raises(PD.PageError):
        PD.load_project("delta")


def test_a_trial_import_never_touches_the_real_settings_and_force_keeps_a_backup(D, monkeypatch, home, tmp_path,
                                                                                  capsys):
    """Must-fix 8."""
    src = tmp_path / "hand.html"
    src.write_text(HAND, encoding="utf-8")
    m = tmp_path / "map.json"
    m.write_text(json.dumps(MAP), encoding="utf-8")
    as_owner(D, monkeypatch)
    page, _ = D._page_paths()
    trial = tmp_path / "trial-items"
    assert D.cmd_page(D.parser().parse_args(["page", "import", "--source", str(src), "--map", str(m),
                                             "--items-dir", str(trial)])) == 0
    assert not PD.page_file(page).exists() and not PD.export_path(page).exists()
    assert (trial / "page" / "needs-you.html").is_file() and (trial / "page" / "page.json").is_file()
    real = ["page", "import", "--source", str(src), "--map", str(m), "--write"]
    PD.save_page(page, {"page": {"confirm_days": 9}, "blocks": []})            # set by `page set`
    with pytest.raises(D.Refused):
        D.cmd_page(D.parser().parse_args(real))
    assert PD.load_page(page)["page"]["confirm_days"] == 9 and not PD.projects()
    capsys.readouterr()
    assert D.cmd_page(D.parser().parse_args(real + ["--force"])) == 0
    assert list(PD.page_file(page).parent.glob("page.json.*.bak"))
    first = PD.projects()[0]
    capsys.readouterr()
    D.cmd_page(D.parser().parse_args(real + ["--force"]))
    got = json.loads(capsys.readouterr().out)
    assert list(PD.project_file(first).parent.glob(first + ".json.*.bak"))
    assert got["replaced"][first]["items"] == len(PD.load_project(first))


def test_a_forged_board_value_does_not_make_a_session_the_owner(D, monkeypatch, home):
    """Nice-to-have 19: setting the board's variable by hand is not the board's proof."""
    two_projects(PD.items_dir())
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "sub")
    monkeypatch.setattr(D, "restricted_caller", lambda: True)
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", "forged")
    with pytest.raises(D.Refused):
        D.cmd_items(D.parser().parse_args(["items", "answer", "b-first", "--verdict", "Yes"]))
    assert not PD.find(PD.load_project("beta"), "b-first").get("answer")


def test_numbers_are_unique_and_an_answered_question_stays_as_asked(tmp_path):
    """Nice-to-haves 15 and 16."""
    alpha, beta = two_projects(tmp_path)
    with pytest.raises(PD.PageError):
        PD.add(alpha, beta, item("a-new", number=3), NOW)                  # b-block holds 3
    with pytest.raises(PD.PageError):
        PD.update(alpha, "a-later", {"number": 4}, NOW, beta)
    PD.record_answer(alpha, "a-later", "Yes", "", "", now=NOW, via="board")
    with pytest.raises(PD.PageError):
        PD.update(alpha, "a-later", {"body": "<p>changed</p>"}, NOW)
    PD.update(alpha, "a-later", {"rank": 2}, NOW)                           # priority still moves
    assert PD.find(alpha, "a-later")["answer"]["via"] == "board"


def test_raw_html_is_the_owners_only_and_project_case_is_one_file(D, monkeypatch, tmp_path, home):
    """Nice-to-haves 10 and 11."""
    as_sub(D, monkeypatch, tmp_path, "Alpha")
    run = lambda *a: D.cmd_items(D.parser().parse_args(["items", *a]))  # noqa: E731
    with pytest.raises(D.Refused):
        run("add", "a-h", "--title", "x", "--ref", "demo-org/alpha#1", "--html", "--body", "<script>x</script>")
    with pytest.raises(D.Refused):
        run("add", "a-h", "--title", "x", "--ref", "demo-org/alpha#1", "--meta", "<b>x</b>")
    two_projects(PD.items_dir())
    assert run("add", "a-h", "--title", "x", "--ref", "demo-org/alpha#1") == 0
    assert PD.projects() == ["alpha", "beta"] and PD.find(PD.load_project("alpha"), "a-h")


def test_the_check_retries_held_answers_and_tells_each_reason_on_its_own(D, monkeypatch, home):
    """Nice-to-haves 13 and 14."""
    alpha, _beta = two_projects(PD.items_dir())
    PD.record_answer(alpha, "a-later", "Yes", "", "", now=NOW, via="board")
    PD.save_project("alpha", alpha)
    monkeypatch.setattr(D, "_page_owner_queue", lambda: [])
    monkeypatch.setattr(D, "_page_check_refs", lambda items: {})
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: "alpha:main")
    res = D._page_check([])
    assert res["retried"] and PD.find(PD.load_project("alpha"), "a-later")["answer"]["routed_to"] == "alpha:main"
    page, _ = D._page_paths()
    told = json.loads(page.with_name("told.json").read_text(encoding="utf-8"))
    assert all(len(k) == 24 for k in told)


def test_the_import_counts_every_section_on_the_page():
    """Nice-to-have 17: a section the reader cannot place is counted, so the import says so."""
    got = PD.import_page(HAND, NOW, MAP)
    assert got["sections"] == got["read_sections"]
    odd = HAND.replace("<main>", '<section class="x" id="outside">lost</section><main>', 1)
    got = PD.import_page(odd, NOW, MAP)
    assert got["sections"] == got["read_sections"] + 1


# ---- review 2 of #1000 -----------------------------------------------------------------------------------------
def test_an_asker_of_the_same_ref_in_another_project_never_gets_the_answer():
    """Must-fix M1: the asker branch is project-checked and compares the whole owner/name#N."""
    sessions = [{"id": "s-b", "name": "beta:asker", "project": "beta", "role": "sub", "live": True},
                {"id": "s-a", "name": "alpha:main", "project": "alpha", "role": "primary", "live": True}]
    queue = [{"ref": "demo-org/beta#12", "sessions": ["beta:asker"]}]
    it = {"id": "a-x", "project": "alpha", "ref": "demo-org/beta#12", "owner": ""}
    assert OP.owner_of(it, sessions, queue, "orch") == "s-a"
    other_org = [{"ref": "other-org/alpha#5", "sessions": ["alpha:asker"]}]
    sessions.append({"id": "s-a2", "name": "alpha:asker", "project": "alpha", "role": "sub", "live": True})
    it2 = {"id": "a-y", "project": "alpha", "ref": "demo-org/alpha#5", "owner": ""}
    assert OP.owner_of(it2, sessions, other_org, "orch") == "s-a"                 # another org's #5 is not ours
    same = [{"ref": "Demo-Org/alpha#5", "sessions": ["alpha:asker"]}]
    assert OP.owner_of(it2, sessions, same, "orch") == "s-a2"                     # the asker, case ignored


def test_two_taps_at_once_deliver_the_words_once(D, monkeypatch, home):
    """N1: a second run while the first is still delivering sees the claim and does not send."""
    two_projects(PD.items_dir())
    as_owner(D, monkeypatch)
    sent, inner = [], []

    def deliver_factory(entries):
        def go(it, text):
            sent.append(text)
            if len(sent) == 1:                          # the second tap arrives mid-delivery
                inner.append(D._answer_item("b-first", "Yes", "", "on the dashboard", "board", []))
            return "beta:main"
        return go
    monkeypatch.setattr(D, "_page_deliver", deliver_factory)
    assert D._answer_item("b-first", "Yes", "", "on the dashboard", "board", [])[0] == "routed"
    assert len(sent) == 1 and inner[0][0] == "already"
    a = PD.find(PD.load_project("beta"), "b-first")["answer"]
    assert a["routed_to"] == "beta:main" and "sending_at" not in a


def test_a_failed_delivery_releases_the_claim_so_the_retry_can_send(D, monkeypatch, home):
    two_projects(PD.items_dir())
    as_owner(D, monkeypatch)
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: None)
    assert D._answer_item("b-first", "Yes", "", "x", "board", [])[0] == "held"
    assert "sending_at" not in PD.find(PD.load_project("beta"), "b-first")["answer"]
    sent = []
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: sent.append(1) or "beta:main")
    assert D._answer_item("b-first", "Yes", "", "x", "board", [])[0] == "routed" and sent == [1]


def test_a_delivered_answer_that_cannot_be_marked_is_said(D, monkeypatch, home, capsys):
    """N3: the mark is retried once, then said (stderr and an urgent digest line), never swallowed."""
    two_projects(PD.items_dir())
    as_owner(D, monkeypatch)
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: "beta:main")
    from interjector import digest as DG
    noted = []
    monkeypatch.setattr(DG, "add", checked_digest(DG, noted))
    real = PD.edit_project
    calls = []

    def flaky(project, fn, base=None):
        calls.append(fn)
        if len(calls) >= 2:                             # the record goes through; every mark is refused
            raise PD.PageError("busy")
        return real(project, fn, base)
    monkeypatch.setattr(PD, "edit_project", flaky)
    assert D._answer_item("b-first", "Yes", "", "x", "board", []) == ("routed", "beta:main")
    assert len(calls) == 3 and noted and noted[0][1] == "blocked"
    assert "not marked routed" in capsys.readouterr().err


def test_route_page_counts_an_answer_it_could_not_take(D, monkeypatch, home, tmp_path):
    """N3: a refused answer is not reported as routed, and the exit says so."""
    two_projects(PD.items_dir())
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "orchestrator")
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: "x:main")
    monkeypatch.setattr(D, "_answer_item", lambda *a, **k: (_ for _ in ()).throw(D.Refused("busy")))
    f = tmp_path / "answers.json"
    f.write_text(json.dumps([{"section": "b-first", "verdict": "Yes"}]), encoding="utf-8")
    assert D.cmd_answers(D.parser().parse_args(["answers", "route-page", "--batch-file", str(f)])) == 1


def test_the_check_says_which_held_answers_it_could_not_retry(D, monkeypatch, home):
    alpha, _beta = two_projects(PD.items_dir())
    PD.record_answer(alpha, "a-later", "Yes", "", "", now=NOW, via="board")
    PD.save_project("alpha", alpha)
    monkeypatch.setattr(D, "_page_owner_queue", lambda: [])
    monkeypatch.setattr(D, "_page_check_refs", lambda items: {})
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: None)
    monkeypatch.setattr(D, "_answer_item", lambda *a, **k: (_ for _ in ()).throw(D.Refused("busy")))
    res = D._page_check([])
    assert res["retry_failed"] and "a-later" in res["retry_failed"][0]
    assert any("a-later" in w for w in res["checks"]["warnings"])


def test_a_file_that_is_not_utf8_is_a_page_error(home):
    """N4."""
    two_projects(PD.items_dir())
    PD.project_file("gamma").write_bytes(bytes([0x7b, 0x22, 0xff, 0xfe, 0x22, 0x7d]))
    with pytest.raises(PD.PageError):
        PD.load_project("gamma")
    items, errors = PD.load_all_safe()
    assert errors and {i["project"] for i in items} == {"alpha", "beta"}


def test_the_message_names_the_project_a_fallback_and_a_relay(D, monkeypatch, home):
    """N5: the orchestrator, taking an answer because no project session runs, is told whose it is and to pass it
    on; the record says it was a fallback; an orchestrator's relay of a chat answer says who relayed it."""
    two_projects(PD.items_dir())
    from interjector import relay
    got = []
    monkeypatch.setattr(relay, "send", lambda sid, text, by, entries=None: got.append((sid, text)) or None)
    monkeypatch.setattr(D, "_page_sessions", lambda entries: [
        {"id": "s-orch", "name": "orch:main", "project": "orch", "role": "primary", "live": True}])
    monkeypatch.setattr(D, "_orchestrator_primary", lambda entries: ("s-orch", "orch:main"))
    monkeypatch.setattr(D.OQ, "enabled", lambda: False)
    as_owner(D, monkeypatch)
    assert D._answer_item("b-first", "Yes", "", "on the dashboard", "board", [])[0] == "routed"
    assert "of project beta" in got[0][1] and "no session of beta is running" in got[0][1]
    assert PD.find(PD.load_project("beta"), "b-first")["answer"]["fallback"] is True
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "orchestrator")
    monkeypatch.setattr(D, "caller_label", lambda entries=None: "orch:main")
    D.cmd_answers(D.parser().parse_args(["answers", "close", "a-later", "--text", "no", "--no-publish"]))
    assert "relayed by orch:main" in got[-1][1]


def test_an_import_never_leaves_an_id_in_two_projects(D, monkeypatch, home, tmp_path):
    """N6: an id another project's file already holds is refused; --out inside the items folder is refused; a
    second --force keeps the first backup; page.json is never read as a project."""
    src = tmp_path / "hand.html"
    src.write_text(HAND, encoding="utf-8")
    m = tmp_path / "map.json"
    m.write_text(json.dumps(MAP), encoding="utf-8")
    as_owner(D, monkeypatch)
    some_id = PD.import_page(HAND, NOW, MAP)
    first_project = sorted(some_id["items"])[0]
    taken = some_id["items"][first_project][0]["id"]
    PD.save_project("zeta", [item(taken)])
    real = ["page", "import", "--source", str(src), "--map", str(m), "--write"]
    with pytest.raises(D.Refused):
        D.cmd_page(D.parser().parse_args(real))
    PD.project_file("zeta").unlink()
    with pytest.raises(D.Refused):
        D.cmd_page(D.parser().parse_args(real + ["--out", str(PD.items_dir() / "export.html")]))
    assert D.cmd_page(D.parser().parse_args(real)) == 0
    D.cmd_page(D.parser().parse_args(real + ["--force"]))
    time.sleep(1.1)
    D.cmd_page(D.parser().parse_args(real + ["--force"]))
    assert len(list(PD.items_dir().glob(first_project + ".json.*.bak"))) == 2
    (PD.items_dir() / "page.json").write_text("{}", encoding="utf-8")
    assert "page" not in PD.projects()
    with pytest.raises(PD.PageError):
        PD.project_file("page")


def test_a_stale_lock_is_taken_over(tmp_path):
    """N2: a lock a dead writer left is taken over after LOCK_STALE_S; a live one is waited on."""
    import os as _os
    two_projects(tmp_path)
    lock = PD.project_file("alpha", tmp_path).with_name(".alpha.lock")
    lock.write_text("1", encoding="utf-8")
    old = time.time() - PD.LOCK_STALE_S - 5
    _os.utime(lock, (old, old))
    with PD.locked("alpha", tmp_path, wait_s=1):
        pass
    assert not lock.exists() and not list(tmp_path.glob("*.stale"))


# ---- review 3 of #1000 (nice-to-haves taken) -----------------------------------------------------------------
def test_a_holder_removes_only_its_own_lock(tmp_path):
    """N1: a lock replaced under its holder (taken over as stale) is not removed by that holder's exit."""
    two_projects(tmp_path)
    lock = PD.project_file("alpha", tmp_path).with_name(".alpha.lock")
    with PD.locked("alpha", tmp_path):
        lock.write_text("someone-else", encoding="utf-8")
    assert lock.read_text(encoding="utf-8") == "someone-else"


def test_a_newer_answer_is_not_marked_or_released_by_an_older_run(tmp_path):
    """N2: the run delivering "Yes" does not mark or release "No", given while it ran."""
    alpha, _beta = two_projects(tmp_path)
    PD.record_answer(alpha, "a-later", "No", "", "", now=NOW, via="board")
    PD.find(alpha, "a-later")["answer"]["sending_at"] = NOW
    assert not PD.mark_routed(alpha, "a-later", "s", NOW, verdict="Yes", note="")
    assert not PD.release_sending(alpha, "a-later", "Yes", "")
    a = PD.find(alpha, "a-later")["answer"]
    assert "routed_to" not in a and a["sending_at"] == NOW
    assert PD.mark_routed(alpha, "a-later", "s", NOW, verdict="No", note="")


def test_the_orchestrators_own_project_is_not_a_fallback(D, monkeypatch, home):
    """N3a: an item of the orchestrator's own project answered to it is no fallback."""
    two_projects(PD.items_dir())
    from interjector import relay
    got = []
    monkeypatch.setattr(relay, "send", lambda sid, text, by, entries=None: got.append(text) or None)
    monkeypatch.setattr(D, "_page_sessions", lambda entries: [
        {"id": "s-orch", "name": "beta:main", "project": "beta", "role": "primary", "live": True}])
    monkeypatch.setattr(D, "_orchestrator_primary", lambda entries: ("s-orch", "beta:main"))
    monkeypatch.setattr(D.OQ, "enabled", lambda: False)
    as_owner(D, monkeypatch)
    assert D._answer_item("b-first", "Yes", "", "x", "board", [])[0] == "routed"
    assert "no session of" not in got[0] and "fallback" not in PD.find(PD.load_project("beta"), "b-first")["answer"]


def test_an_answer_another_run_is_delivering_counts_as_sent(D, monkeypatch, home, tmp_path):
    """N4: route-page does not call an answer being delivered right now "no session took it"."""
    beta = two_projects(PD.items_dir())[1]
    PD.record_answer(beta, "b-first", "Yes", "", "", now=time.time(), via="board")
    PD.find(beta, "b-first")["answer"]["sending_at"] = time.time()
    PD.save_project("beta", beta)
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "orchestrator")
    sent = []
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda it, text: sent.append(1) or "x:main")
    f = tmp_path / "answers.json"
    f.write_text(json.dumps([{"section": "b-first", "verdict": "Yes"}]), encoding="utf-8")
    assert D.cmd_answers(D.parser().parse_args(["answers", "route-page", "--batch-file", str(f)])) == 0
    assert sent == []


def test_a_folder_that_refuses_writes_is_said_at_once(tmp_path, monkeypatch):
    """N5: a permission error with no lock file there is the folder's, not a busy writer."""
    two_projects(tmp_path)

    def refuse(*a, **k):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(PD.os, "open", refuse)
    t0 = time.time()
    with pytest.raises(PD.PageError, match="cannot be locked"):
        with PD.locked("alpha", tmp_path, wait_s=5):
            pass
    assert time.time() - t0 < 2


# ---- review 4 of #1000 -------------------------------------------------------------------------------------------
def test_a_lock_being_deleted_is_waited_on_not_called_a_folder_error(tmp_path, monkeypatch):
    """Must-fix 1: on Windows a lock being deleted gives PermissionError and is gone a moment later; that is a busy
    lock, so the waiter tries again rather than refusing (a lasting permission error is still said, see N5's test)."""
    two_projects(tmp_path)
    real_open = PD.os.open
    calls = []

    def delete_pending(path, flags, *a):
        calls.append(path)
        if len(calls) <= 2:                     # the holder's file is delete-pending, then gone
            raise PermissionError(13, "delete pending")
        return real_open(path, flags, *a)
    monkeypatch.setattr(PD.os, "open", delete_pending)
    with PD.locked("alpha", tmp_path, wait_s=5):
        pass
    assert len(calls) == 3


def test_a_lock_check_that_itself_raises_is_still_a_busy_lock(tmp_path, monkeypatch):
    """Must-fix 1, related: the existence check may raise PermissionError on a delete-pending file (Python 3.12)."""
    two_projects(tmp_path)
    real_open = PD.os.open
    calls = []

    def delete_pending(path, flags, *a):
        calls.append(path)
        if len(calls) == 1:
            raise PermissionError(13, "delete pending")
        return real_open(path, flags, *a)
    monkeypatch.setattr(PD.os, "open", delete_pending)
    monkeypatch.setattr(PD.os.path, "exists", lambda p: (_ for _ in ()).throw(PermissionError(13, "pending")))
    with PD.locked("alpha", tmp_path, wait_s=5):
        pass
