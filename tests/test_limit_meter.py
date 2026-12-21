"""The limit meter: a status-line step records each rate-limit window's reading next to the weighted use
since the session's last sample, and a read-only report prints weighted work per 1% of each window.

Synthetic data only: a made-up home, Claude config folder, sessions and transcripts under pytest's tmp_path.
Every percent, price and token count here is invented.
"""
import io
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (str(CORE), str(CORE / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import limit_meter as M  # noqa: E402
import gnomonkit  # noqa: E402

OPUS, SONNET = "claude-opus-5-5", "claude-sonnet-5-5"     # 20 and 10 USD per million output tokens
T0 = 1_749_999_960.0                                        # a fixed, made-up moment in the past
RESET_7D = T0 + 3 * 86400
RESET_5H = T0 + 3 * 3600


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")) or k in ("CLAUDE_CONFIG_DIR",):
            monkeypatch.delenv(k, raising=False)
    gk = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return gk


@pytest.fixture
def projects(tmp_path):
    p = tmp_path / "claude-config" / "projects" / "c--work-alpha"
    p.mkdir(parents=True)
    return p


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def turn(mid, t, out=0, model=OPUS, text="synthetic reply"):
    return json.dumps({"type": "assistant", "cwd": "/work/alpha", "timestamp": iso(t),
                       "message": {"id": mid, "role": "assistant", "model": model,
                                   "content": [{"type": "text", "text": text}],
                                   "usage": {"input_tokens": 0, "output_tokens": out,
                                             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}})


def write(path, lines, mode="a"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode, encoding="utf-8") as fh:
        for line in lines:
            fh.write(line + "\n")


def payload(transcript, sid="sess-a", seven=None, five=None, model=OPUS):
    rl = {}
    if seven is not None:
        rl["seven_day"] = {"used_percentage": seven, "resets_at": RESET_7D}
    if five is not None:
        rl["five_hour"] = {"used_percentage": five, "resets_at": RESET_5H}
    d = {"session_id": sid, "transcript_path": str(transcript), "cwd": "/work/alpha",
         "model": {"id": model, "display_name": "Synthetic"}}
    if rl:
        d["rate_limits"] = rl
    return d


def samples(home):
    p = Path(M.samples_path())
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


# ---- reading the status line ---------------------------------------------------------------------
def test_windows_reads_each_window_present_and_skips_bad_ones():
    w = M.windows({"rate_limits": {"seven_day": {"used_percentage": 41, "resets_at": RESET_7D + 17},
                                   "five_hour": {"used_percentage": "x", "resets_at": RESET_5H},
                                   "seven_day_extra": {"used_percentage": 3.5, "resets_at": iso(RESET_7D)}}})
    assert set(w) == {"seven_day", "seven_day_extra"}
    assert w["seven_day"] == {"pct": 41.0, "resets": RESET_7D}           # rounded to the minute
    assert w["seven_day_extra"]["resets"] == RESET_7D                   # an ISO reset works too
    assert M.windows({}) == {} and M.windows({"rate_limits": "nope"}) == {}


# ---- the step ------------------------------------------------------------------------------------
def test_step_appends_a_sample_with_the_new_use_and_no_transcript_text(home, projects):
    tr = projects / "sess-a.jsonl"
    write(tr, [turn("m1", T0, out=1_000_000, text="SECRET-SYNTHETIC-TEXT")])
    M.record(payload(tr, seven=10), now=T0 + 5)
    s = samples(home)
    assert len(s) == 1
    assert s[0]["windows"] == {"seven_day": {"pct": 10.0, "resets": RESET_7D}}
    assert s[0]["use"] == {OPUS: pytest.approx(20.0)}
    assert s[0]["sid"] == "sess-a" and s[0]["at"] == T0 + 5
    raw = Path(M.samples_path()).read_text(encoding="utf-8")
    assert "SECRET-SYNTHETIC-TEXT" not in raw and "/work/alpha" not in raw


def test_step_counts_each_message_once_across_lines_and_calls(home, projects):
    tr = projects / "sess-a.jsonl"
    write(tr, [turn("m1", T0, out=500_000), turn("m1", T0, out=1_000_000)])   # one message, two lines
    M.record(payload(tr, seven=10), now=T0 + 1)
    write(tr, [turn("m1", T0, out=1_000_000), turn("m2", T0 + 2, out=500_000, model=SONNET)])
    M.record(payload(tr, seven=11), now=T0 + 3)
    s = samples(home)
    assert [x["use"] for x in s] == [{OPUS: pytest.approx(20.0)}, {SONNET: pytest.approx(5.0)}]


def test_step_includes_the_sessions_subagents(home, projects):
    tr = projects / "sess-a.jsonl"
    write(tr, [turn("m1", T0, out=1_000_000)])
    write(projects / "sess-a" / "subagents" / "agent-x1.jsonl", [turn("s1", T0, out=1_000_000, model=SONNET)])
    M.record(payload(tr, seven=10), now=T0 + 1)
    assert samples(home)[0]["use"] == {OPUS: pytest.approx(20.0), SONNET: pytest.approx(10.0)}


def test_step_skips_a_repeat_with_nothing_new_and_records_a_moved_reading(home, projects):
    tr = projects / "sess-a.jsonl"
    write(tr, [turn("m1", T0, out=1_000)])
    M.record(payload(tr, seven=10), now=T0 + 1)
    M.record(payload(tr, seven=10), now=T0 + 2)          # nothing new: no sample
    M.record(payload(tr, seven=11), now=T0 + 3)          # the window moved: a sample, no use
    s = samples(home)
    assert len(s) == 2 and s[1]["use"] == {} and s[1]["windows"]["seven_day"]["pct"] == 11.0


def test_step_without_rate_limits_records_nothing(home, projects):
    tr = projects / "sess-a.jsonl"
    write(tr, [turn("m1", T0, out=1_000)])
    M.record(payload(tr), now=T0 + 1)
    assert samples(home) == []


def test_step_never_raises_on_bad_input(home, tmp_path):
    M.record({"session_id": "x", "transcript_path": str(tmp_path / "missing.jsonl"),
              "rate_limits": {"seven_day": {"used_percentage": 5, "resets_at": RESET_7D}}}, now=T0)
    M.record({"rate_limits": None}, now=T0)
    M.record("not a dict", now=T0)
    assert len(samples(tmp_path)) == 1                  # the reading is kept even with no transcript


def test_step_command_prints_a_short_meter_line_and_quiet_prints_nothing(home, projects, monkeypatch, capsys):
    tr = projects / "sess-a.jsonl"
    write(tr, [turn("m1", T0, out=1_000)])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload(tr, seven=41.5, five=12))))
    assert gnomonkit.main(["meter", "step"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == "5h 12% · 7d 42%" or out == "5h 12% | 7d 42%"
    monkeypatch.setattr(sys, "stdin", io.StringIO("garbage"))
    assert gnomonkit.main(["meter", "step", "--quiet"]) == 0
    assert capsys.readouterr().out == ""


# ---- the report ----------------------------------------------------------------------------------
def _sample(at, pct, kind="seven_day", resets=RESET_7D, use=None, sid="sess-a"):
    return {"v": 1, "at": at, "sid": sid, "windows": {kind: {"pct": pct, "resets": resets}}, "use": use or {}}


def test_report_pairs_each_rise_with_transcript_use_per_model(projects):
    # All-opus hours cost 20 USD per 1%; all-sonnet hours 10 USD per 1%; a mixed hour counts for "all" only.
    lines = []
    for i in range(3):
        lines.append(turn("o%d" % i, T0 + i * 3600 + 60, out=1_000_000))                  # 20 USD
    for i in range(3, 5):
        lines.append(turn("s%d" % i, T0 + i * 3600 + 60, out=1_000_000, model=SONNET))    # 10 USD
    lines.append(turn("x5a", T0 + 5 * 3600 + 60, out=500_000))                            # 10 USD
    lines.append(turn("x5b", T0 + 5 * 3600 + 120, out=1_000_000, model=SONNET))           # 10 USD
    write(projects / "sess-a.jsonl", lines)
    write(projects / "sess-a" / "subagents" / "agent-y.jsonl", [])
    ss = [_sample(T0, 10)] + [_sample(T0 + (i + 1) * 3600, 11 + i) for i in range(6)]
    r = M.report(ss, projects=str(projects.parent))
    w = r["windows"]["seven_day"]
    assert w["intervals"] == 6
    rows = {row["model"]: row for row in w["rows"]}
    assert rows[OPUS]["median"] == pytest.approx(20.0) and rows[OPUS]["n"] == 3
    assert rows[SONNET]["median"] == pytest.approx(10.0) and rows[SONNET]["n"] == 2
    assert rows["all"]["n"] == 6 and rows["all"]["median"] == pytest.approx(20.0)
    assert rows["all"]["low"] == pytest.approx(10.0) and rows["all"]["high"] == pytest.approx(20.0)


def test_report_counts_subagents_and_dedups_by_message_id(projects):
    write(projects / "sess-a.jsonl", [turn("m1", T0 + 60, out=500_000), turn("m1", T0 + 61, out=500_000)])
    write(projects / "sess-a" / "subagents" / "agent-z.jsonl", [turn("m2", T0 + 120, out=500_000)])
    r = M.report([_sample(T0, 10), _sample(T0 + 3600, 12)], projects=str(projects.parent))
    row = {x["model"]: x for x in r["windows"]["seven_day"]["rows"]}["all"]
    assert row["median"] == pytest.approx(10.0)          # 20 USD over 2 points


def test_report_waits_for_the_percent_to_rise_and_splits_windows_at_a_reset(projects):
    write(projects / "sess-a.jsonl", [turn("a", T0 + 60, out=1_000_000), turn("b", T0 + 4000, out=1_000_000),
                                      turn("c", T0 + 9000, out=1_000_000)])
    later = RESET_7D + 7 * 86400
    ss = [_sample(T0, 10), _sample(T0 + 3600, 10), _sample(T0 + 7200, 12),     # 40 USD over 2 points
          _sample(T0 + 8000, 0, resets=later), _sample(T0 + 9600, 1, resets=later)]  # new window: 20 over 1
    r = M.report(ss, projects=str(projects.parent))
    w = r["windows"]["seven_day"]
    assert w["intervals"] == 2 and w["resets_seen"] == 2
    assert sorted(x["rate"] for x in w["detail"]) == [pytest.approx(20.0), pytest.approx(20.0)]


def test_report_works_with_only_a_weekly_window(projects):
    write(projects / "sess-a.jsonl", [turn("a", T0 + 60, out=1_000_000)])
    r = M.report([_sample(T0, 3), _sample(T0 + 3600, 4)], projects=str(projects.parent))
    assert list(r["windows"]) == ["seven_day"]


def test_report_falls_back_to_the_samples_own_use_where_transcripts_are_gone(projects):
    ss = [_sample(T0, 10), _sample(T0 + 1800, 10, use={OPUS: 10.0}), _sample(T0 + 3600, 11, use={OPUS: 10.0})]
    r = M.report(ss, projects=str(projects.parent))
    w = r["windows"]["seven_day"]
    assert w["detail"][0]["source"] == "samples" and w["detail"][0]["rate"] == pytest.approx(20.0)


def test_report_command_prints_rows_and_json(home, projects, capsys):
    write(projects / "sess-a.jsonl", [turn("a", T0 + 60, out=1_000_000)])
    os.makedirs(os.path.dirname(M.samples_path()), exist_ok=True)
    with open(M.samples_path(), "w", encoding="utf-8") as fh:
        for s in (_sample(T0, 3), _sample(T0 + 3600, 4)):
            fh.write(json.dumps(s) + "\n")
        fh.write("not json\n")
    assert gnomonkit.main(["meter", "report", "--days", "0"]) == 0
    out = capsys.readouterr().out
    assert "7-day" in out and OPUS in out and "20.00" in out
    assert gnomonkit.main(["meter", "report", "--json", "--days", "0"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["windows"]["seven_day"]["rows"][0]["model"] == "all"


def test_report_with_no_samples_says_how_to_enable_the_step(home, capsys):
    assert gnomonkit.main(["meter", "report"]) == 0
    assert "statusLine" in capsys.readouterr().out


def test_latest_gives_the_newest_live_reading_per_window(home):
    os.makedirs(os.path.dirname(M.samples_path()), exist_ok=True)
    with open(M.samples_path(), "w", encoding="utf-8") as fh:
        for s in (_sample(T0, 3), _sample(T0 + 60, 5, sid="sess-b"), _sample(T0 + 30, 4),
                  _sample(T0 + 10, 2, kind="five_hour", resets=T0 - 60)):         # that one has reset
            fh.write(json.dumps(s) + "\n")
    got = M.latest(now=T0 + 120)
    assert got == {"seven_day": {"pct": 5.0, "resets": RESET_7D, "at": T0 + 60}}


def test_a_resumed_session_counts_only_its_recent_use_at_first_sight(home, projects):
    tr = projects / "sess-a.jsonl"
    write(tr, [turn("old", T0 - 86400, out=1_000_000), turn("new", T0 - 30, out=500_000)])
    M.record(payload(tr, seven=10), now=T0)
    assert samples(home)[0]["use"] == {OPUS: pytest.approx(10.0)}
    write(projects / "sess-a" / "subagents" / "agent-late.jsonl", [turn("sub", T0 - 7200, out=500_000)])
    M.record(payload(tr, seven=10), now=T0 + 60)        # a subagent file new to a known session counts whole
    assert samples(home)[1]["use"] == {OPUS: pytest.approx(10.0)}


@pytest.mark.parametrize("argv", [["--help"], ["meter", "--help"], ["meter", "step", "--help"], ["meter", "report", "--help"]])
def test_help_texts_format(argv, capsys):
    with pytest.raises(SystemExit) as e:
        gnomonkit.main(argv)
    assert e.value.code == 0 and "usage" in capsys.readouterr().out
