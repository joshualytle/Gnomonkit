"""Planning sessions: the agenda, the seed, the meeting page's promises and the outcome read-back.

Synthetic data only: made-up projects (example-org/...), made-up item titles and a made-up speaker.
Nothing reaches GitHub: gather() is exercised with the work-source calls replaced.
"""
import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import plansession as PS  # noqa: E402

SKILL = ROOT / "plugins" / "core" / "skills" / "planning-sessions"
PAGE = (SKILL / "meeting.html").read_text(encoding="utf-8")
DOC = (SKILL / "SKILL.md").read_text(encoding="utf-8")
CFG = {"max_questions": 5, "followups": 1, "voice": "buttery", "speak": True, "paused_mode": "last", "since_days": 14}


def facts():
    return [
        {"folder": "/work/alpha-app", "name": "alpha-app", "repo": "example-org/alpha-app", "share": 30,
         "items": [{"ref": "example-org/alpha-app#12", "number": 12, "state": "active",
                    "title": "Offline sync for notes", "next_step": "write the conflict tests"},
                   {"ref": "example-org/alpha-app#15", "number": 15, "state": "open", "title": "Dark mode settings page"},
                   {"ref": "example-org/alpha-app#16", "number": 16, "state": "blocked", "title": "Export to spreadsheet"}],
         "prs": [{"number": 40, "title": "Faster start-up", "draft": False}, {"number": 41, "title": "WIP", "draft": True}],
         "waiting_on_owner": [{"ref": "example-org/ops#3", "title": "Approve the store listing"}],
         "shipped": [{"kind": "pr", "ref": "example-org/alpha-app#38", "title": "Login screen"}]},
        {"folder": "/work/beta-tool", "name": "beta-tool", "repo": "example-org/beta-tool", "share": 50, "items": []},
        {"folder": "/work/gamma-lab", "name": "gamma-lab", "repo": "example-org/gamma-lab", "items": []},
    ]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "none.toml"))
    monkeypatch.delenv("GNOMONKIT_DISPATCH_PAUSED_PROJECTS", raising=False)
    C._CACHE.clear() if hasattr(C, "_CACHE") else None
    return tmp_path


# ---- the agenda ----------------------------------------------------------------------------------
def test_projects_in_share_order_with_paused_last_and_two_to_five_questions():
    a = PS.build_agenda(facts(), CFG, ["gamma-lab"], "2026-01-01T00:00:00Z", now=0)
    assert [p["name"] for p in a["projects"]] == ["beta-tool", "alpha-app", "gamma-lab"]
    for p in a["projects"]:
        n = len(p["questions"])
        assert (n == 1 and p["paused"]) or 2 <= n <= 5, (p["name"], n)
        assert len({q["id"] for q in p["questions"]}) == n
    alpha = a["projects"][1]
    kinds = [q["kind"] for q in alpha["questions"]]
    assert kinds[0] == "direction" and kinds[-1] == "next-feature" and "unblock" in kinds
    assert "write the conflict tests" in alpha["questions"][0]["text"]
    assert alpha["questions"][0]["about"] == "example-org/alpha-app#12"
    assert not any("WIP" in q["text"] for q in alpha["questions"])     # draft PRs are not asked about
    assert a["projects"][2]["questions"][0]["kind"] == "paused"
    assert [q["id"] for q in a["closing"]["questions"]] == ["new-projects", "start"]


def test_paused_projects_can_be_left_out_and_come_from_the_dispatch_setting(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_PAUSED_PROJECTS", "gamma-lab, other")
    a = PS.build_agenda(facts(), dict(CFG, paused_mode="omit"), PS.paused_entries(), "x", now=0)
    assert [p["name"] for p in a["projects"]] == ["beta-tool", "alpha-app"] and a["left_out"] == ["gamma-lab"]


def test_max_questions_is_respected():
    a = PS.build_agenda(facts(), dict(CFG, max_questions=2), [], "x", now=0)
    assert all(len(p["questions"]) == 2 for p in a["projects"])


def test_cli_agenda_from_facts_and_seed(tmp_path, capsys):
    f = tmp_path / "facts.json"
    f.write_text(json.dumps({"projects": facts()}), encoding="utf-8")
    out = tmp_path / "agenda.json"
    assert gnomonkit.main(["plan-session", "agenda", "--facts", str(f), "--paused", "gamma-lab", "--out", str(out)]) == 0
    agenda = json.loads(out.read_text(encoding="utf-8"))
    assert agenda["kind"] == PS.KIND_AGENDA and agenda["settings"]["voice"] == "buttery"
    capsys.readouterr()
    assert gnomonkit.main(["plan-session", "seed", str(out), "--out-dir", str(tmp_path / "seed")]) == 0
    writes = json.loads(capsys.readouterr().out)["writes"]
    assert [w["doc_id"] for w in writes] == ["meta"] + [p["id"] for p in agenda["projects"]]
    assert all(w["collection"] == "agenda" and os.path.isfile(w["file_path"]) for w in writes)
    meta = json.loads(Path(writes[0]["file_path"]).read_text(encoding="utf-8"))
    assert meta["project_ids"] == [p["id"] for p in agenda["projects"]] and "projects" not in meta


def test_seed_refuses_what_is_not_an_agenda(tmp_path):
    f = tmp_path / "x.json"
    f.write_text("{}", encoding="utf-8")
    assert gnomonkit.main(["plan-session", "seed", str(f)]) == 2


def test_gather_turns_failed_reads_into_notes(monkeypatch):
    from gnomonkit_cmds import _work_source as W
    from gnomonkit_cmds import _owner_queue as OQ
    monkeypatch.setattr(PS, "repo_of", lambda folder: "example-org/alpha-app")
    issue = {"number": 7, "title": "Make the sync faster", "state": "OPEN", "labels": [{"name": "gk:work"},
             {"name": "gk:open"}], "body": "## Next step\n\nprofile it\n", "comments": [], "updatedAt": "2026-01-02T00:00:00Z"}

    def list_issues(repo, state="open", **kw):
        return [issue] if state == "open" else []

    def gh_json(args, cwd=None):
        raise W.GhError("offline", "offline")

    monkeypatch.setattr(W, "list_issues", list_issues)
    monkeypatch.setattr(W, "gh_json", gh_json)
    monkeypatch.setattr(OQ, "owner_issues", lambda repo: [])
    f = PS.gather("/work/alpha-app", "2026-01-01T00:00:00Z")
    assert f["items"][0]["title"] == "Make the sync faster" and f["items"][0]["next_step"] == "profile it"
    assert any("open pull requests" in n for n in f["notes"]) and any("what shipped" in n for n in f["notes"])


# ---- the page --------------------------------------------------------------------------------------
def test_page_uses_the_capabilities_the_skill_declares_and_survives_without_them():
    for cap in ("db", "tts", "dictation", "sample"):
        assert 'use("%s")' % cap in PAGE and "%s: {}" % cap in DOC
    assert 'window.claude && typeof window.claude.use === "function"' in PAGE
    assert "Reading and typing" in PAGE                      # says which mode it is in
    assert 'collection("agenda")' in PAGE and 'collection("answers")' in PAGE
    assert "Copy answers" in PAGE and "not reaching Claude here" in PAGE


def test_page_carries_no_agenda_data_and_no_external_code():
    assert not re.search(r"<script[^>]+src=", PAGE)
    assert "example-org" not in PAGE and "project_ids" in PAGE  # the order comes from the seeded meta
    for k in ("Pause", "Skip project", "Come back later", "what I heard"):
        assert k.lower() in PAGE.lower(), k


def test_page_theme_tokens_and_guarded_storage():
    assert ':root:not([data-theme="light"])' in PAGE and ':root[data-theme="dark"]' in PAGE
    assert re.search(r"body\s*\{[^}]*background:", PAGE)
    assert "localStorage" in PAGE and "try {" in PAGE.split("function local")[1][:120]


def test_dictation_starts_from_the_click_with_nothing_awaited_before_it():
    body = PAGE.split("function micClick")[1].split("function wireDictation")[0]
    assert "await" not in body.split("S.dict.start()")[0]


# ---- the outcome -------------------------------------------------------------------------------------
def agenda():
    return PS.build_agenda(facts(), CFG, ["gamma-lab"], "x", now=0)


def test_outcome_from_answers_quotes_verbatim_and_prints_commands(tmp_path, capsys):
    a = agenda()
    alpha = a["projects"][1]
    docs = [
        {"id": alpha["id"], "data": {"project": alpha["id"], "status": "done", "answers": [
            {"qid": "q1", "question": alpha["questions"][0]["text"], "about": "example-org/alpha-app#12",
             "text": "Yes, but sync only the starred notes first.", "mode": "voice"},
            {"qid": "q4", "about": "example-org/alpha-app#15", "text": "Drop it, we don't need dark mode.", "mode": "typed"},
            {"qid": "q5", "text": "Add a weekly digest e-mail.", "mode": "voice", "kind": "next-feature"}]}},
        {"id": "_closing", "data": {"status": "done", "answers": [
            {"qid": "new-projects", "text": "A small recipe tracker.", "mode": "voice"},
            {"qid": "start", "text": "no", "mode": "typed"}]}},
    ]
    af, df = tmp_path / "agenda.json", tmp_path / "answers.json"
    af.write_text(json.dumps(a), encoding="utf-8")
    df.write_text(json.dumps({"documents": docs}), encoding="utf-8")
    assert gnomonkit.main(["plan-session", "outcome", "--answers", str(df), "--agenda", str(af), "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    o = next(p for p in res["projects"] if p["id"] == alpha["id"])
    assert o["direction"][0]["change"] == "Yes, but sync only the starred notes first."
    assert o["stop"][0]["ref"] == "example-org/alpha-app#15"
    assert o["new_items"][0]["goal"] == "Add a weekly digest e-mail."
    assert any(c.startswith("gnomonkit work new") for c in o["commands"])
    assert res["closing"]["new_projects"][0]["what"] == "A small recipe tracker." and not res["closing"]["start"]
    assert next(p for p in res["projects"] if p["name"] == "beta-tool")["status"] == "not reached"
    assert json.loads((Path(os.environ["GNOMONKIT_HOME"]) / "plan-session" / "last.json").read_text())["session_id"]
    assert gnomonkit.main(["plan-session", "outcome", "--answers", str(df), "--agenda", str(af), "--no-record"]) == 0
    text = capsys.readouterr().out
    assert '"Yes, but sync only the starred notes first."' in text and "nothing filed" in text.lower()


def test_outcome_prefers_the_minute_the_owner_confirmed():
    a = agenda()
    pid = a["projects"][0]["id"]
    heard = {"summary": "Keep going.", "direction": [], "new_items": [{"title": "CSV import", "goal": "import CSV files"}],
             "stop": [], "keep": []}
    res = PS.outcome_from_answers([{"id": pid, "status": "done", "heard": heard, "correction": "and Excel too",
                                    "answers": [{"qid": "q2", "text": "Add CSV import"}]}], a)
    o = res["projects"][0]
    assert o["new_items"] == [{"title": "CSV import", "goal": "import CSV files", "from": "summary"}]
    assert o["correction"] == "and Excel too" and "and Excel too" in PS.outcome_text(res)


def test_outcome_reads_a_folder_saved_with_out_dir(tmp_path):
    a = agenda()
    pid = a["projects"][0]["id"]
    d = tmp_path / "answers"
    d.mkdir()
    (d / ("%s.json" % pid)).write_text(json.dumps({"status": "skipped", "answers": []}), encoding="utf-8")
    res = PS.outcome_from_answers(PS.read_answers(str(d)), a)
    assert res["projects"][0]["status"] == "skipped"


TRANSCRIPT = """\
Meeting notes
00:00:05
Sam Example
Okay, let's start.
[00:00:10] Assistant Bot: First, alpha-app. Offline sync for notes is in progress.
[00:00:20] Sam Example: Keep it, but only sync starred notes.
[00:00:31] Assistant Bot: Dark mode settings page has not started.
[00:00:40] Sam Example: Stop that one, not needed.
[00:00:50] Sam Example: Also it should have a weekly digest.
Sam Example (00:01:02): beta-tool is fine as it is.
[00:01:10] Assistant Bot: Any new projects?
[00:01:15] Sam Example: A recipe tracker for the family.
"""


def test_transcript_lines_are_placed_by_project_and_item(tmp_path, capsys):
    a = agenda()
    res = PS.outcome_from_transcript("Sam Example: Before we start, the weather is nice.\n" + TRANSCRIPT, a,
                                     ["sam example"])
    alpha = next(p for p in res["projects"] if p["name"] == "alpha-app")
    assert alpha["direction"][0] == {"ref": "example-org/alpha-app#12",
                                     "change": "Keep it, but only sync starred notes.", "from": "transcript"}
    assert alpha["stop"][0]["ref"] == "example-org/alpha-app#15"
    beta = next(p for p in res["projects"] if p["name"] == "beta-tool")
    assert beta["said"][0]["words"] == "beta-tool is fine as it is."
    assert res["closing"]["new_projects"][0]["what"] == "A recipe tracker for the family."
    assert [u["words"] for u in res["unplaced"]] == ["Before we start, the weather is nice.", "Okay, let's start."]


def test_transcript_needs_the_agenda_and_a_known_speaker(tmp_path):
    t = tmp_path / "t.txt"
    t.write_text(TRANSCRIPT, encoding="utf-8")
    af = tmp_path / "agenda.json"
    af.write_text(json.dumps(agenda()), encoding="utf-8")
    assert gnomonkit.main(["plan-session", "outcome", "--transcript", str(t)]) == 2
    assert gnomonkit.main(["plan-session", "outcome", "--transcript", str(t), "--agenda", str(af),
                           "--speaker", "Nobody Here", "--no-record"]) == 2
    assert gnomonkit.main(["plan-session", "outcome", "--transcript", str(t), "--agenda", str(af),
                           "--speaker", "Sam Example", "--no-record"]) == 0
