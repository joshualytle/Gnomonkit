"""gnomonkit work cost: what a finished item cost, measured from synthetic transcripts, and the local ledger.

Synthetic data only: made-up repositories, session ids and transcripts (tests/cost_fixtures.py), a fake
`gh` (tests/fake_gh.py) and a temporary GNOMONKIT_HOME and Claude config folder.
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins", "core"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cost_fixtures as F  # noqa: E402
from gnomonkit_cmds import _plan as P  # noqa: E402
from gnomonkit_cmds import _work_cost as K  # noqa: E402
from gnomonkit_cmds import _work_source as W  # noqa: E402
from test_work_items import REPO, SID, body, cli, gh  # noqa: E402,F401

SUB = "5e55b0b0-0000-4000-8000-000000000002"
ORCH = "5e55c0c0-0000-4000-8000-000000000003"
NOTER = "5e55d0d0-0000-4000-8000-000000000004"
T0 = time.time() - 6 * 3600


def projects(gh):
    return os.path.join(str(gh.claude_config), "projects")


def roles(gh, data):
    path = os.path.join(str(gh.home), "dispatch", "roles.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def marker(kind, sid, t, text=""):
    return {"body": "%s\n\n%s" % (text, W.marker(kind, "s-" + sid[:4], sid[:8], "lab-box")), "createdAt": F.iso(t)}


def issue(number=7, comments=(), state="CLOSED", text=None, milestone=None):
    return {"number": number, "title": "Synthetic item", "body": text if text is not None else body(),
            "state": state, "labels": [{"name": "gk:work"}], "createdAt": F.iso(T0 - 3600),
            "closedAt": F.iso(T0 + 3 * 3600) if state == "CLOSED" else None, "comments": list(comments),
            "milestone": {"title": milestone} if milestone else None}


# ---- size lines -------------------------------------------------------------------------------------
def test_size_line_is_read_and_rewritten_without_touching_other_lines():
    b = "Goal text\n\nBlocked by: #3\nSize: m\n"
    assert P.item_size(b) == "M"
    assert P.item_size("Size: XL") is None and P.item_size("") is None
    out = P.set_item_size(b, "L")
    assert P.item_size(out) == "L" and "Blocked by: #3" in out and out.count("Size:") == 1
    assert P.item_size(P.set_item_size(out, None)) is None


# ---- who held it, and when --------------------------------------------------------------------------
def test_a_dispatched_sub_counts_from_its_start_with_its_subagents_until_it_claims_another_item(gh):
    roles(gh, {SUB: {"role": "sub", "work": REPO + "#7", "parent_id": ORCH, "sessionId": SUB}})
    F.write_transcript(projects(gh), SUB, [
        F.turn("m1", T0), F.turn("m2", T0 + 60),
        F.turn("m3", T0 + 120, command="python gnomonkit.py work claim 9"),
        F.turn("m4", T0 + 180)],
        subagents={"a1": [F.turn("s1", T0 + 90), F.turn("s2", T0 + 200)]})
    rec = K.item_cost(REPO, issue(), projects=projects(gh), samples=[])
    s = rec["sessions"][SUB]
    assert s["source"] == "transcript" and s["why"] == "work"
    assert s["turns"] == 4 and rec["usd"] == 4 * F.USD_PER_TURN      # m1, m2, s1 and m3 (the claim turn itself)
    assert rec["complete"] is True and rec["by_model"] == {F.MODEL: 4.0}
    assert rec["state"] == "closed" and rec["closed"]


def test_an_orchestrator_counts_only_while_it_held_the_item_and_a_note_adds_nothing(gh):
    marks = [marker("claim", ORCH, T0 + 100), marker("note", NOTER, T0 + 150), marker("claim", SUB, T0 + 300)]
    F.write_transcript(projects(gh), ORCH, [F.turn("o%d" % i, T0 + i * 100) for i in range(6)])
    F.write_transcript(projects(gh), NOTER, [F.turn("n1", T0 + 150)])
    rec = K.item_cost(REPO, issue(comments=marks), projects=projects(gh), samples=[])
    assert set(rec["sessions"]) == {ORCH[:8], SUB[:8]}
    assert rec["sessions"][ORCH[:8]]["usd"] == 3.0                   # turns at 100, 200 and 300
    assert rec["sessions"][SUB[:8]]["source"] == "missing"
    assert rec["complete"] is False


def test_a_release_ends_the_hold_and_a_new_claim_starts_it_again(gh):
    marks = [marker("claim", ORCH, T0), marker("state", ORCH, T0 + 150, "State: review."),
             marker("claim", ORCH, T0 + 350)]
    F.write_transcript(projects(gh), ORCH, [F.turn("o%d" % i, T0 + i * 100) for i in range(5)])
    rec = K.item_cost(REPO, issue(comments=marks), projects=projects(gh), samples=[])
    assert rec["sessions"][ORCH[:8]]["turns"] == 3                  # 0, 100 held; 200, 300 released; 400 again


def test_a_lost_transcript_falls_back_to_the_limit_meter_samples_and_is_marked_incomplete(gh):
    roles(gh, {SUB: {"role": "sub", "work": REPO + "#7", "sessionId": SUB}})
    samples = [{"v": 1, "at": T0 + 10, "sid": SUB, "use": {F.MODEL: 2.5}, "windows": {}},
               {"v": 1, "at": T0 + 20, "sid": ORCH, "use": {F.MODEL: 9.0}, "windows": {}}]
    rec = K.item_cost(REPO, issue(), projects=projects(gh), samples=samples)
    assert rec["sessions"][SUB]["source"] == "samples" and rec["usd"] == 2.5 and rec["complete"] is False


def test_descendants_of_the_sub_count_whole_but_not_one_started_for_another_item(gh):
    child, other = "5e55e0e0-0000-4000-8000-000000000005", "5e55f0f0-0000-4000-8000-000000000006"
    roles(gh, {SUB: {"work": REPO + "#7", "sessionId": SUB},
               child: {"parent_id": SUB, "sessionId": child},
               other: {"parent_id": SUB, "sessionId": other, "work": REPO + "#8"}})
    assert K.roles_sessions(REPO + "#7") == {SUB: "work", child: "descendant"}


# ---- the ledger -------------------------------------------------------------------------------------
def test_the_ledger_never_lowers_a_saved_cost_and_adds_new_sessions(tmp_path):
    path = str(tmp_path / "ledger.jsonl")
    ref = "example-org/work-notes#7"
    K.save(F.ledger_record(ref, 5.0, sid="aaaa0000"), path)
    K.save(F.ledger_record(ref, 3.0, sid="aaaa0000"), path)          # a re-close that found less
    assert K.read_ledger(path)[ref]["usd"] == 5.0
    folded = K.save(F.ledger_record(ref, 2.0, sid="bbbb0000"), path)
    assert folded["usd"] == 7.0 and set(folded["sessions"]) == {"aaaa0000", "bbbb0000"}
    lines = open(path, encoding="utf-8").read().splitlines()
    K.save(F.ledger_record(ref, 2.0, sid="bbbb0000"), path)          # nothing new: not appended
    assert len(open(path, encoding="utf-8").read().splitlines()) == len(lines)


def test_a_more_complete_figure_replaces_an_equal_one_from_samples(tmp_path):
    path = str(tmp_path / "ledger.jsonl")
    ref = "example-org/work-notes#7"
    K.save(F.ledger_record(ref, 4.0, sid="aaaa0000", complete=False), path)
    assert K.read_ledger(path)[ref]["complete"] is False
    K.save(F.ledger_record(ref, 4.0, sid="aaaa0000", complete=True), path)
    assert K.read_ledger(path)[ref]["complete"] is True


# ---- the commands -----------------------------------------------------------------------------------
def _claimed_item(gh, n=7, text=None):
    gh.issue(REPO, n, "Synthetic item", text if text is not None else body(), labels=("gk:work", "gk:active"),
             comments=[marker("claim", SID, T0)])
    F.write_transcript(projects(gh), SID, [F.turn("c%d-%d" % (n, i), T0 + i * 60) for i in range(3)])


def test_close_saves_the_cost_locally_and_writes_nothing_about_it_to_github(gh, capsys):
    _claimed_item(gh, text=P.set_item_size(body(), "S"))
    rc, out, err = cli(capsys, "close", "7", "--repo", REPO)
    assert rc == 0, err
    assert "cost ledger" in out
    rec = K.read_ledger()[(REPO + "#7").lower()]
    assert rec["usd"] == 3.0 and rec["size"] == "S" and rec["state"] == "closed" and rec["closed"]
    for args in gh.writes():
        text = " ".join(a for a in args if not a.endswith(".md"))   # not the temp body file's path
        assert "$" not in text and "cost" not in text.lower()
    assert all("cost" not in json.dumps(c).lower() for c in gh.load()["repos"][REPO]["issues"]["7"]["comments"])


def test_cost_shows_without_saving_unless_asked(gh, capsys):
    _claimed_item(gh)
    rc, out, _ = cli(capsys, "cost", "7", "--repo", REPO, "--json")
    assert rc == 0 and json.loads(out)["usd"] == 3.0 and json.loads(out)["saved"] is False
    assert not os.path.exists(K.ledger_path())
    rc, out, _ = cli(capsys, "cost", "7", "--repo", REPO, "--save")
    assert rc == 0 and "saved in the local cost ledger" in out
    assert gh.writes() == []


def test_backfill_saves_closed_items_whose_transcripts_remain_and_list_reads_them(gh, capsys):
    _claimed_item(gh, 7)
    gh.issue(REPO, 8, "Nobody here", body(), labels=("gk:work",), state="CLOSED")
    data = gh.load()
    data["repos"][REPO]["issues"]["7"]["state"] = "CLOSED"
    gh.save(data)
    rc, out, err = cli(capsys, "cost", "--backfill", "--repo", REPO, "--json")
    assert rc == 0, err
    row = json.loads(out)["repos"][0]
    assert row["saved"] == 1 and row["nothing_here"] == 1
    rc, out, _ = cli(capsys, "cost", "--backfill", "--repo", REPO, "--json")
    assert json.loads(out)["repos"][0]["unchanged"] == 1
    rc, out, _ = cli(capsys, "cost", "--list", "--json")
    items = json.loads(out)["items"]
    assert [i["ref"] for i in items] == [REPO + "#7"] and items[0]["usd"] == 3.0
