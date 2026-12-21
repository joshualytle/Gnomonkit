"""The plan status file (hooks/gk_planstatus.py, `gnomonkit plan`): what is read, what is set, the cycle, the credit
estimate, the one finding on a plan change, the import of the old subscription file, and its readers.

Synthetic data only: a made-up GNOMONKIT_HOME under pytest's tmp_path, invented plans, percents, times and counters.
No network, no login, no Claude Code process and no scheduled task: every reading is injected.
"""
import datetime as dt
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE), str(CORE / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_loginwatch as LW  # noqa: E402
import gk_planstatus as PS  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402

MAIL = "someone" + chr(64) + "example.invalid"     # built at runtime: synthetic, never a real address
NOW = dt.datetime(2026, 3, 10, 12, 0, tzinfo=dt.timezone.utc).timestamp()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_") or k.startswith("CLAUDE_PLUGIN_OPTION_") or k == "ANTHROPIC_API_KEY":
            monkeypatch.delenv(k, raising=False)
    gk = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "off")
    C._CACHE.clear()
    yield gk
    C._CACHE.clear()


def outbox(home):
    d = home / "owner-outbox"
    return sorted(d.glob("*.json")) if d.is_dir() else []


def write_meter(home, limits, at_ms=None):
    home.mkdir(parents=True, exist_ok=True)
    (home / "plan-meter.json").write_text(json.dumps({"v": 1, "at": at_ms or int(NOW * 1000), "limits": limits}),
                                          encoding="utf-8")


def fake_auth(json_answer, text_answer):
    def runner(argv, timeout=30.0):
        return json.dumps(json_answer) if "--json" in argv else text_answer
    return runner


# ---- nothing readable: everything unknown, nothing fails ---------------------------------------------------------
def test_no_inputs_at_all_write_every_value_unknown(home):
    res = PS.refresh(NOW, windows=None, login={}, ask=False)
    st = res["status"]
    for g in PS.GROUPS:
        assert st[g]["source"] == "unknown", g
    assert st["plan"] == {"name": None, "tier": None, "source": "unknown", "as_of": None}
    assert st["api_credit"]["included"] is None
    assert res["finding"] is None and not outbox(home)
    saved = json.loads((home / "plan-status.json").read_text(encoding="utf-8"))
    assert saved["v"] == 1 and saved["plan"]["source"] == "unknown"
    assert all("unknown" in line for line in PS.lines(st)[:10])


def test_read_of_a_missing_or_broken_file_gives_the_whole_shape(home):
    st = PS.read(now=NOW)
    assert set(PS.GROUPS) <= set(st) and st["plan"]["source"] == "unknown"
    home.mkdir(parents=True)
    (home / "plan-status.json").write_text("{broken", encoding="utf-8")
    assert PS.read(now=NOW)["weekly_window"]["source"] == "unknown"


def test_the_daily_pass_runs_once_a_day_and_never_raises(home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "on")
    monkeypatch.setattr(PS, "read_sign_in", lambda now, **kw: {})
    assert PS.refresh_if_due(NOW) is not None
    assert PS.refresh_if_due(NOW + 3600) is None
    assert PS.refresh_if_due(NOW + 86400) is not None
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "off")
    assert PS.refresh_if_due(NOW + 3 * 86400) is None


def test_the_daily_pass_asks_claude_code_nothing(home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "on")
    monkeypatch.setattr(LW, "last_result", lambda now=None, max_age_s=0: None)
    monkeypatch.setattr(LW, "read_login", lambda *a, **k: pytest.fail("the daily pass started Claude Code"))
    res = PS.refresh_if_due(NOW)
    assert res["status"]["sign_in"]["source"] == "unknown"


# ---- a fake Claude Code answer and a fake status-line snapshot ---------------------------------------------------
def test_a_fake_auth_answer_and_a_fake_snapshot_produce_the_right_file(home, tmp_path):
    resets_5h, resets_7d = NOW + 2 * 3600, NOW + 3 * 86400
    write_meter(home, [
        {"kind": "five_hour", "percentUsed": 23.5, "resetsAt": PS.iso(resets_5h), "at": int((NOW - 60) * 1000)},
        {"kind": "seven_day", "percentUsed": 41.0, "resetsAt": PS.iso(resets_7d), "at": int((NOW - 120) * 1000)},
    ])
    runner = fake_auth({"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": "2026-03-30T08:00:00Z",
                        "email": MAIL, "orgName": "Example Org"},
                       "Account: someone\nSign-in ends: between 2026-03-28 and 2026-03-30 (2026-03-30T08:00:00Z)\n")
    login = LW.read_login(path=str(tmp_path / "no-credentials.json"), env={}, runner=runner)
    st = PS.refresh(NOW, login=login)["status"]
    assert st["session_window"]["used_pct"] == 23.5 and st["session_window"]["resets_at"] == PS.iso(resets_5h)
    assert st["session_window"]["source"] == "product" and st["session_window"]["as_of"] == PS.iso(NOW - 60)
    assert st["weekly_window"]["used_pct"] == 41.0 and st["weekly_window"]["resets_at"] == PS.iso(resets_7d)
    assert st["sign_in"]["source"] == "product" and st["sign_in"]["ends_at"] == "2026-03-30T08:00:00Z"
    assert st["sign_in"]["earliest"].startswith("2026-03-2")
    assert st["plan"]["source"] == "unknown"                 # the answer had no plan fields: never a guess
    text = (home / "plan-status.json").read_text(encoding="utf-8")
    assert "example.invalid" not in text and "Example Org" not in text


AUTH = {"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": "2026-03-30T08:00:00Z",
        "email": MAIL, "orgName": "Example Org", "orgId": "0000-synthetic"}


def login_for(tmp_path, **plan):
    runner = fake_auth({**AUTH, **plan}, "Sign-in ends: 2026-03-30T08:00:00Z\n")
    return LW.read_login(path=str(tmp_path / "no-credentials.json"), env={}, runner=runner)


def secretary():
    sys.path.insert(0, str(IJ))
    try:
        from interjector import secretary as SEC
    finally:
        sys.path.remove(str(IJ))
    return SEC


# One fake Claude Code answer per plan tier: the right plan, price and source in the file, and the judge route the
# secretary's auto setting picks from that file (with a key command set). Whether a plan includes API credit is
# never read from a table: unknown leaves auto on the api route; a credit of 0 the user set turns it off.
@pytest.mark.parametrize("sub,tier,name,price,credit,route", [
    ("pro", "pro", "Pro", 20.0, None, "api"),
    ("pro", "pro", "Pro", 20.0, 0.0, "off"),
    ("max", "max_5x", "Max 5x", 100.0, None, "api"),
    ("max", "max_20x", "Max 20x", 200.0, 50.0, "api"),
    ("max", "max_20x", "Max 20x", 200.0, 0.0, "off"),
    ("team", "team_standard", "Team Standard", None, None, "api"),
])
def test_a_fake_answer_per_plan_tier_gives_the_right_file_and_judge_route(home, tmp_path, sub, tier, name, price,
                                                                          credit, route):
    if credit is not None:
        PS.set_user(NOW - 60, credit_usd=credit)
    st = PS.refresh(NOW, login=login_for(tmp_path, subscriptionType=sub, planTier=tier), windows={})["status"]
    assert st["plan"]["name"] == name and st["plan"]["tier"] == tier and st["plan"]["source"] == "product"
    assert st["price"]["monthly_usd"] == price
    assert st["price"]["source"] == ("derived" if price else "unknown")
    raw = PS.read_status()
    assert PS.plan_name(raw) == name
    assert PS.api_credit_included(raw) is (None if credit is None else credit > 0)
    SEC = secretary()
    chosen, why = SEC.choose("auto", "print-key", PS.api_credit_included(), [], None)
    assert chosen == route, why


def test_the_product_plan_wins_over_a_typed_name_and_is_kept_between_reads(home, tmp_path):
    PS.set_user(NOW - 60, name="Something typed")
    st = PS.refresh(NOW, login=login_for(tmp_path, subscriptionType="max", planTier="max_5x"), windows={})["status"]
    assert st["plan"]["name"] == "Max 5x" and st["plan"]["source"] == "product"
    st = PS.refresh(NOW + 60, login={}, windows={})["status"]          # nothing read this time: the last reading holds
    assert st["plan"]["name"] == "Max 5x" and st["plan"]["as_of"] == PS.iso(NOW)


def test_odd_plan_fields_are_dropped(home, tmp_path):
    st = PS.refresh(NOW, login=login_for(tmp_path, subscriptionType="a b <c>", planTier=["x"]), windows={})["status"]
    assert st["plan"]["source"] == "unknown"


def test_the_sign_in_watch_keeps_the_plan_in_its_saved_pass(tmp_path):
    runner = fake_auth({**AUTH, "subscriptionType": "pro", "planTier": "pro"}, "Sign-in ends: 2026-03-30T08:00:00Z\n")
    r = LW.check(NOW, path=str(tmp_path / "none.json"), env={}, state={}, save=False, runner=runner,
                 conf={"warn_days": 7, "urgent_days": 2})
    assert r["plan"] == {"subscription": "pro", "tier": "pro"}
    assert "example.invalid" not in json.dumps(r) and "Example Org" not in json.dumps(r)


def test_a_window_whose_reset_passed_is_unknown_and_another_sign_in_method_is_not_applicable(home, tmp_path):
    write_meter(home, [{"kind": "seven_day", "percentUsed": 90.0, "resetsAt": PS.iso(NOW - 60)}])
    login = LW.read_login(path=str(tmp_path / "none.json"), env={"ANTHROPIC_API_KEY": "x"}, runner=fake_auth({}, ""))
    st = PS.refresh(NOW, login=login)["status"]
    assert st["weekly_window"]["source"] == "unknown" and st["weekly_window"]["used_pct"] is None
    assert st["sign_in"]["source"] == "unknown" and st["sign_in"]["note"]


# ---- the plan table, user values winning -------------------------------------------------------------------------
@pytest.mark.parametrize("name,price", [("Pro", 20.0), ("max 20x", 200.0), ("Claude Max 5x", 100.0),
                                        ("Some other plan", None)])
def test_a_user_set_name_fills_only_the_price_from_the_table(home, name, price):
    st = PS.set_user(NOW, name=name)["status"]
    assert st["plan"]["name"] == name and st["plan"]["source"] == "user" and st["plan"]["as_of"] == PS.iso(NOW)
    assert st["price"]["monthly_usd"] == price and st["price"]["source"] == ("derived" if price else "unknown")
    assert st["api_credit"]["included"] is None and st["api_credit"]["source"] == "unknown"   # never from a table


def test_the_users_own_price_and_credit_win_over_the_table(home):
    st = PS.set_user(NOW, name="Pro", monthly_usd=17.0, credit_usd=0.0)["status"]
    assert st["price"] == {"monthly_usd": 17.0, "source": "user", "as_of": PS.iso(NOW)}
    assert st["api_credit"]["included"] is False and st["api_credit"]["source"] == "user"


# ---- the cycle ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bill_day,today,start,nxt", [
    (15, "2026-03-10", "2026-02-15", "2026-03-15"),
    (15, "2026-03-15", "2026-03-15", "2026-04-15"),        # the bill date itself starts a cycle
    (31, "2026-02-10", "2026-01-31", "2026-02-28"),        # 31 falls on February's last day
    (31, "2028-02-10", "2028-01-31", "2028-02-29"),        # a leap year
    (31, "2026-02-28", "2026-02-28", "2026-03-31"),
    (30, "2026-03-01", "2026-02-28", "2026-03-30"),
    (29, "2026-03-29", "2026-03-29", "2026-04-29"),
    (31, "2026-04-30", "2026-04-30", "2026-05-31"),
    (5, "2026-01-03", "2025-12-05", "2026-01-05"),         # back over the year
    (5, "2026-12-20", "2026-12-05", "2027-01-05"),         # on over the year
    (1, "2026-01-01", "2026-01-01", "2026-02-01"),
])
def test_cycle_arithmetic(bill_day, today, start, nxt):
    s, n = PS.cycle(bill_day, dt.date.fromisoformat(today))
    assert (s.isoformat(), n.isoformat()) == (start, nxt)


@pytest.mark.parametrize("bad", [0, 32, True, "5"])
def test_cycle_refuses_a_day_that_is_not_1_to_31(bad):
    with pytest.raises(ValueError):
        PS.cycle(bad, dt.date(2026, 1, 1))


def test_the_cycle_is_as_of_the_read_not_the_last_write(home):
    PS.set_user(NOW, bill_day=12)
    st = PS.read(now=NOW + 5 * 86400)                       # 2026-03-15: a new cycle began on the 12th
    assert st["cycle"]["start"] == "2026-03-12" and st["cycle"]["next_bill_date"] == "2026-04-12"


# ---- the credit estimate -----------------------------------------------------------------------------------------
def count(day, route, model, calls, tin=None, tout=None, purpose="watch"):
    """Synthetic judged calls through the secretary's own counter, dated `day` (noon local time)."""
    at = dt.datetime.fromisoformat(day + "T12:00:00").timestamp()
    for _ in range(calls):
        PS.add_usage(route, model, purpose, tin, tout, now=at)


def test_credit_estimate_without_a_counter_is_the_whole_amount_labelled_an_estimate(home):
    st = PS.set_user(NOW, name="Example plan", credit_usd=100.0, bill_day=1)["status"]
    e = st["credit_estimate"]
    assert e["source"] == "derived" and e["estimate"] is True
    assert e["used_usd"] == 0 and e["remaining_usd"] == 100.0 and "no judge counter" in e["note"]


def test_credit_estimate_counts_the_api_route_in_this_cycle_only(home):
    count("2026-03-05", "api", "claude-haiku-5-5", 10, 200_000, 10_000)      # 2,000,000 in, 100,000 out
    count("2026-03-05", "headless", "claude-haiku-5-5", 4, 900_000, 900_000)  # plan usage, not credit
    count("2026-03-05", "api", "unlisted-model", 2, 500, 5)
    count("2026-03-05", "local", "some-local-agent", 3)
    count("2026-03-05", "api", "claude-haiku-5-5", 1, 100, 10, purpose="trial")
    count("2026-02-20", "api", "claude-haiku-5-5", 5, 10**8, 0)               # the cycle before
    st = PS.set_user(NOW, name="Example plan", credit_usd=100.0, bill_day=1)["status"]
    e = st["credit_estimate"]
    lo, hi = PS.PRICES["haiku-5-5"]
    expected = round(((2_000_000 + 100) * lo + (100_000 + 10) * hi) / 1e6, 4)
    assert e["used_usd"] == expected and e["remaining_usd"] == round(100.0 - expected, 4)
    assert e["calls"] == 20 and e["unpriced_calls"] == 2


def test_credit_estimate_is_unknown_without_a_bill_day_and_says_none_for_a_plan_without_credit(home):
    assert PS.set_user(NOW, credit_usd=100.0)["status"]["credit_estimate"]["source"] == "unknown"
    st = PS.set_user(NOW, name="Pro", credit_usd=0.0, bill_day=3)["status"]
    assert st["credit_estimate"]["source"] == "unknown" and "no API credit" in st["credit_estimate"]["note"]


def test_the_journal_cost_line_comes_from_the_counter(home):
    from gnomonkit_cmds import _journal as J
    assert J.judge_cost("2026-03-05") is None
    count("2026-03-05", "api", "claude-haiku-5-5", 3, 300, 10)
    count("2026-03-05", "headless", "claude-haiku-5-5", 1, 50, 5)
    c = J.judge_cost("2026-03-05")
    assert c["calls"] == 4 and c["input_tokens"] == 950 and c["text"].startswith("judge: 4 calls")
    assert "estimated $" in c["text"] and "API credit" in c["text"] and "usage limits" in c["text"]


# ---- a plan change: exactly one finding --------------------------------------------------------------------------
def test_a_plan_change_is_exactly_one_finding_and_an_unchanged_run_none(home):
    first = PS.set_user(NOW, name="Pro")
    assert first["finding"] is None and not outbox(home)            # a first set is not a change
    assert PS.refresh(NOW + 60, windows={}, login={})["finding"] is None
    changed = PS.set_user(NOW + 120, name="Max 20x")
    assert changed["finding"] == {"from": "Pro ($20 a month)", "to": "Max 20x ($200 a month)"}
    boxes = outbox(home)
    assert len(boxes) == 1
    entry = json.loads(boxes[0].read_text(encoding="utf-8"))
    assert entry["argv"][:2] == ["owner", "file"] and "Plan changed from Pro" in entry["argv"][3]
    for t in (NOW + 180, NOW + 86400):
        assert PS.refresh(t, windows={}, login={})["finding"] is None
    assert len(outbox(home)) == 1
    assert PS.read(now=NOW + 86400)["last_change"]["to"] == "Max 20x ($200 a month)"


def test_a_plan_change_read_from_the_product_is_exactly_one_finding(home, tmp_path):
    PS.refresh(NOW, login=login_for(tmp_path, subscriptionType="pro", planTier="pro"), windows={})
    assert not outbox(home)
    res = PS.refresh(NOW + 86400, login=login_for(tmp_path, subscriptionType="max", planTier="max_5x"), windows={})
    assert res["finding"] == {"from": "Pro ($20 a month)", "to": "Max 5x ($100 a month)"}
    for t in (NOW + 2 * 86400, NOW + 3 * 86400):
        again = PS.refresh(t, login=login_for(tmp_path, subscriptionType="max", planTier="max_5x"), windows={})
        assert again["finding"] is None
    assert len(outbox(home)) == 1
    hist = PS.history()
    assert [(r["plan"], r["monthly_usd"]) for r in hist] == [("Max 5x", 100.0)]   # this month's row follows it


def test_a_price_change_alone_is_a_finding(home):
    PS.set_user(NOW, name="Pro")
    assert PS.set_user(NOW + 60, monthly_usd=17.0)["finding"]["to"] == "Pro ($17 a month)"
    assert len(outbox(home)) == 1


# ---- the old subscription file -----------------------------------------------------------------------------------
def test_the_old_subscription_file_is_imported_once_as_user(home):
    home.mkdir(parents=True)
    old = [{"from": "2025-01", "plan": "Alpha", "monthly_usd": 20}, {"from": "2026-02", "plan": "Beta", "monthly_usd": 40},
           {"from": "2999-01", "plan": "Later", "monthly_usd": 99}]
    (home / "subscription.json").write_text(json.dumps(old), encoding="utf-8")
    st = PS.read(now=NOW)
    assert st["plan"]["name"] == "Beta" and st["plan"]["source"] == "user" and st["price"]["monthly_usd"] == 40.0
    assert not (home / "plan-status.json").exists()           # a reader imports in memory, writes nothing
    res = PS.refresh(NOW, windows={}, login={})
    assert res["finding"] is None and res["status"]["imported_from"] == "subscription.json"
    assert [r["plan"] for r in res["status"]["history"]] == ["Alpha", "Beta", "Later"]
    (home / "subscription.json").write_text(json.dumps([{"from": "2026-03", "plan": "Gamma", "monthly_usd": 1}]),
                                            encoding="utf-8")
    assert PS.refresh(NOW + 60, windows={}, login={})["status"]["plan"]["name"] == "Beta"   # once only


def test_the_effectiveness_report_reads_the_plan_history_from_the_status_file(home):
    import importlib.util
    spec = importlib.util.spec_from_file_location("effectiveness_plan_status",
                                                  CORE / "skills" / "effectiveness" / "effectiveness.py")
    E = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(E)
    assert E.load_subscription(None)["status"] == "missing"
    PS.set_user(NOW, name="Example plan", monthly_usd=31.0)
    sub = E.load_subscription(None)
    assert sub["status"] == "ok" and sub["schedule"][0]["plan"] == "Example plan"
    assert E.load_subscription(home / "plan-status.json")["schedule"] == sub["schedule"]


def test_the_preference_reader_answers_plan_keys_from_the_status_file(home):
    import gk_prefs as P
    PS.set_user(NOW, name="Example plan", monthly_usd=12.5, bill_day=9, credit_usd=0.0)
    r = P.Reader(home=str(home), env={"GNOMONKIT_HOME": str(home)})
    assert r.get("plan.label").value == "Example plan" and r.get("plan.monthly_usd").value == 12.5
    assert r.get("plan.bill_day").value == 9 and r.get("plan.bill_day").decided


# ---- the command -------------------------------------------------------------------------------------------------
def cli(capsys, *argv):
    rc = gnomonkit.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def test_plan_set_status_and_refresh_commands(home, capsys, monkeypatch):
    rc, out, _ = cli(capsys, "plan", "set", "--name", "Max", "--bill-day", "31", "--credit", "40")
    assert rc == 0 and "Plan: Max [user" in out and "Next bill date:" in out
    rc, _, err = cli(capsys, "plan", "set", "--bill-day", "0")
    assert rc == 2 and "1 to 31" in err
    rc, _, err = cli(capsys, "plan", "set")
    assert rc == 2 and "say what to set" in err
    rc, out, _ = cli(capsys, "plan", "status", "--json")
    data = json.loads(out)
    assert data["status"]["plan"]["name"] == "Max" and data["status"]["plan"]["source"] == "user"
    assert data["status"]["bill"]["day"] == 31
    assert data["status"]["api_credit"]["included"] is True
    monkeypatch.setattr(PS, "read_sign_in", lambda now, **kw: {})
    rc, out, _ = cli(capsys, "plan", "refresh")
    assert rc == 0 and "Session window: unknown" in out
    rc, out, _ = cli(capsys, "plan", "set", "--name", "")
    assert rc == 0 and "Plan: unknown" in out


# ---- the readers: health and the board ---------------------------------------------------------------------------
def test_the_health_pass_and_the_board_show_the_file(home):
    sys.path.insert(0, str(IJ))
    try:
        from interjector import board as B
        from interjector import health as HL
    finally:
        sys.path.remove(str(IJ))
    PS.set_user(NOW, name="Max", bill_day=2)
    calls = []
    v = HL.plan_status(NOW, refresh=True, refresher=lambda now: calls.append(now))
    assert calls == [NOW] and v["groups"]["plan"]["name"] == "Max" and v["groups"]["plan"]["source"] == "user"
    assert v["groups"]["cycle"]["next_bill_date"] == "2026-04-02"
    page = B._plan_section(v)
    assert 'id="plan"' in page and "Plan: Max" in page and "Next bill date: 2026-04-02" in page


def test_the_health_refresh_records_the_judge_route_and_the_board_shows_usage(home, monkeypatch):
    sys.path.insert(0, str(IJ))
    try:
        from interjector import board as B
        from interjector import health as HL
    finally:
        sys.path.remove(str(IJ))
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "on")
    monkeypatch.setattr(PS, "read_sign_in", lambda now, **kw: {})
    monkeypatch.setattr(HL, "judge_route", lambda: {"on": True, "route": "off", "model": "", "active": False,
                                                    "why": "auto: no key command is set"})
    write_meter(home, [{"kind": "five_hour", "percentUsed": 12.0, "resetsAt": PS.iso(NOW + 3600)},
                       {"kind": "seven_day", "percentUsed": 34.0, "resetsAt": PS.iso(NOW + 86400)}])
    v = HL.plan_status(NOW, refresh=True)
    assert v["groups"]["judge"]["route"] == "off" and "no key command" in v["groups"]["judge"]["why"]
    page = B._plan_section(v)
    assert "Judge route: off" in page and "Session window: 12% used" in page and "Weekly window: 34% used" in page
    assert PS.iso(NOW + 3600) in page


def test_core_and_interjector_ship_the_same_module():
    assert (CORE / "hooks" / "gk_planstatus.py").read_bytes() == (IJ / "hooks" / "gk_planstatus.py").read_bytes(), \
        "plugins/interjector/hooks/gk_planstatus.py must be a byte-identical copy of core's"


# ---- review 1 ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("typed,sub,tier", [("Claude Pro", "pro", "pro"), ("pro", "pro", "pro"),
                                            ("max 20x", "max", "max_20x"), ("Claude Max 5x", "max", "max_5x")])
def test_a_typed_alias_then_the_same_tier_read_from_claude_code_is_no_finding(home, tmp_path, typed, sub, tier):
    PS.set_user(NOW - 60, name=typed)
    res = PS.refresh(NOW, login=login_for(tmp_path, subscriptionType=sub, planTier=tier), windows={})
    assert res["finding"] is None and not outbox(home)
    assert PS.same_plan("Some plan", " some  PLAN") and not PS.same_plan("Pro", "Max 5x")


def test_the_cycle_uses_the_local_date(home):
    local = dt.datetime(2026, 3, 12, 0, 30).timestamp()          # just after local midnight on the bill day
    st = PS.set_user(local, bill_day=12)["status"]
    assert st["cycle"]["start"] == "2026-03-12" and st["cycle"]["next_bill_date"] == "2026-04-12"


def test_a_window_whose_reset_passed_since_the_refresh_reads_as_stale(home):
    write_meter(home, [{"kind": "five_hour", "percentUsed": 55.0, "resetsAt": PS.iso(NOW + 3600)}])
    PS.refresh(NOW, login={})
    text = "\n".join(PS.lines(PS.read(now=NOW + 7200), NOW + 7200))
    assert "Session window: reset at" in text and "stale" in text and "55% used then" in text


def _boom(exc):
    def f(*a, **k):
        raise exc
    return f


def test_a_failed_daily_pass_says_why_and_the_health_view_shows_it(home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "on")
    monkeypatch.setattr(PS, "refresh", _boom(OSError(30, "disk is read-only", "/somewhere/plan-status.json")))
    res = PS.refresh_if_due(NOW)
    assert "disk is read-only" in res["error"]
    v = PS.view(now=NOW, error=res["error"])
    assert v["refresh_error"] and "Daily refresh failed" in v["lines"][-1]


def test_a_failed_write_queues_no_finding(home, monkeypatch):
    PS.set_user(NOW, name="Pro")
    monkeypatch.setattr(PS, "_atomic_write", _boom(OSError("full")))
    with pytest.raises(OSError):
        PS.set_user(NOW + 60, name="Max 20x")
    assert not outbox(home)


def test_a_newer_format_file_is_never_written_over(home, capsys, monkeypatch):
    home.mkdir(parents=True)
    newer = {"v": 2, "plan": {"name": "kept"}}
    (home / "plan-status.json").write_text(json.dumps(newer), encoding="utf-8")
    with pytest.raises(PS.NewerFormat):
        PS.set_user(NOW, name="Pro")
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "on")
    monkeypatch.setattr(PS, "read_sign_in", lambda now, **kw: {})
    assert "newer" in PS.refresh_if_due(NOW)["error"]
    rc, _, err = cli(capsys, "plan", "set", "--bill-day", "3")
    assert rc == 2 and "newer" in err
    assert json.loads((home / "plan-status.json").read_text(encoding="utf-8")) == newer
    assert PS.read(now=NOW)["plan"]["source"] == "unknown"


# ---- review 2 ---------------------------------------------------------------------------------------------------
def _ij():
    sys.path.insert(0, str(IJ))
    try:
        from interjector import board as B
        from interjector import health as HL
    finally:
        sys.path.remove(str(IJ))
    return B, HL


def test_the_board_shows_the_last_health_pass_refresh_failure(home, monkeypatch):
    B, HL = _ij()
    monkeypatch.setattr(HL, "load_state", lambda: {"plan": {"refresh_error": "OSError: Permission denied"}})
    v = HL.plan_status(NOW, refresh=False)
    assert v["refresh_error"] == "OSError: Permission denied"
    assert "Daily refresh failed: OSError: Permission denied" in B._plan_section(v)
    PS.refresh(NOW, windows={}, login={})                    # refreshed since: no longer due, the old failure is gone
    assert HL.plan_status(NOW + 60, refresh=False)["refresh_error"] is None


def test_a_refresh_error_carries_no_path_or_file_data():
    e = OSError(13, "Permission denied", os.path.join("synthetic-dir", "plan-status.json"))
    assert PS.error_text(e) == "PermissionError: Permission denied"
    assert PS.error_text(ValueError("secret-looking file text")) == \
        "ValueError while reading or writing the plan status file"


def test_a_newer_format_message_names_no_path(home):
    home.mkdir(parents=True)
    (home / "plan-status.json").write_text(json.dumps({"v": 3}), encoding="utf-8")
    with pytest.raises(PS.NewerFormat) as got:
        PS.set_user(NOW, name="Pro")
    assert str(home) not in str(got.value) and "format 3" in str(got.value)


def test_a_plan_set_during_a_refresh_is_kept_and_not_queued_twice(home, monkeypatch):
    PS.set_user(NOW - 120, name="Pro")
    real = PS.read_windows

    def set_meanwhile(now, **kw):                            # a `plan set` finishes while the refresh reads
        PS.set_user(NOW - 60, name="Max 20x", bill_day=7)
        return real(now, **kw)
    monkeypatch.setattr(PS, "read_windows", set_meanwhile)
    res = PS.refresh(NOW, login={})
    st = PS.read(now=NOW)
    assert st["user"]["name"] == "Max 20x" and st["bill"]["day"] == 7
    assert res["finding"] is None and len(outbox(home)) == 1      # the set's own finding, once


def test_window_groups_carry_a_stale_flag(home):
    write_meter(home, [{"kind": "five_hour", "percentUsed": 55.0, "resetsAt": PS.iso(NOW + 3600)},
                       {"kind": "seven_day", "percentUsed": 20.0, "resetsAt": PS.iso(NOW + 86400)}])
    PS.refresh(NOW, login={})
    g = PS.view(now=NOW + 7200)["groups"]
    assert g["session_window"]["stale"] is True and g["weekly_window"]["stale"] is False


# ---- a user-set name against the product's reading (#999) -------------------------------------------------------
def _board():
    sys.path.insert(0, str(IJ))
    try:
        from interjector import board as B
    finally:
        sys.path.remove(str(IJ))
    return B


def test_a_product_tier_that_differs_from_a_user_name_wins_and_is_one_finding(home, tmp_path):
    PS.set_user(NOW - 40 * 86400, name="Pro", monthly_usd=20.0, credit_usd=5.0)
    login = login_for(tmp_path, subscriptionType="max", planTier="max_5x")
    res = PS.refresh(NOW, login=login, windows={})
    st = res["status"]
    assert st["plan"]["name"] == "Max 5x" and st["plan"]["tier"] == "max_5x" and st["plan"]["source"] == "product"
    assert st["price"] == {"monthly_usd": 100.0, "source": "derived", "as_of": PS.iso(NOW)}   # not the old $20
    ov = st["plan"]["overridden"]
    assert ov["name"] == "Pro" and ov["monthly_usd"] == 20.0 and ov["set_at"] == PS.iso(NOW - 40 * 86400)
    assert st["api_credit"]["monthly_usd"] == 5.0 and st["api_credit"]["source"] == "user"   # credit never guessed
    text = PS.lines(st, NOW)
    said = [x for x in text if "overrides" in x]
    assert len(said) == 1 and "Pro" in said[0] and "40 days old" in said[0]
    boxes = outbox(home)
    assert len(boxes) == 1                                      # one finding, not a change and an override both
    title = json.loads(boxes[0].read_text(encoding="utf-8"))["argv"][3]
    assert "Pro" in title and "Max 5x" in title and "user-set" in title
    for t in (NOW + 3600, NOW + 86400, NOW + 2 * 86400):        # not one per pass
        PS.refresh(t, login=login, windows={})
    assert len(outbox(home)) == 1
    page = _board()._plan_section(PS.view(now=NOW + 2 * 86400))
    assert "Plan: Max 5x" in page and page.count("overrides") == 1
    assert PS.view(now=NOW)["groups"]["plan"]["overridden"]["name"] == "Pro"


def test_a_user_name_wins_when_the_product_reports_nothing_or_a_tier_the_table_lacks(home, tmp_path):
    PS.set_user(NOW - 60, name="Max 20x")
    st = PS.refresh(NOW, login={}, windows={})["status"]
    assert st["plan"]["name"] == "Max 20x" and st["plan"]["source"] == "user" and "overridden" not in st["plan"]
    assert st["price"]["monthly_usd"] == 200.0
    st = PS.refresh(NOW + 60, login=login_for(tmp_path, subscriptionType="team", planTier="team_standard"),
                    windows={})["status"]
    assert st["plan"]["name"] == "Max 20x" and st["plan"]["source"] == "user" and "overridden" not in st["plan"]
    assert st["price"]["monthly_usd"] == 200.0
    assert not [x for x in PS.lines(st, NOW + 60) if "overrides" in x]


def test_a_product_tier_that_agrees_with_the_user_name_keeps_the_users_price(home, tmp_path):
    PS.set_user(NOW - 60, name="max 5x", monthly_usd=90.0)
    st = PS.refresh(NOW, login=login_for(tmp_path, subscriptionType="max", planTier="max_5x"), windows={})["status"]
    assert st["plan"]["source"] == "product" and "overridden" not in st["plan"]
    assert st["price"]["monthly_usd"] == 90.0 and st["price"]["source"] == "user"
    assert not outbox(home)


def test_a_name_set_after_the_last_reading_wins_until_a_newer_reading(home, tmp_path):
    login = login_for(tmp_path, subscriptionType="max", planTier="max_5x")
    PS.set_user(NOW - 60, name="Pro")
    PS.refresh(NOW, login=login, windows={})
    assert len(outbox(home)) == 1
    st = PS.set_user(NOW + 60, name="Max 20x")["status"]          # set after the stored reading: it wins
    assert st["plan"]["name"] == "Max 20x" and st["plan"]["source"] == "user" and "overridden" not in st["plan"]
    assert st["price"]["monthly_usd"] == 200.0
    st = PS.refresh(NOW + 120, login={}, windows={})["status"]    # no new reading (another sign-in): still the user's
    assert st["plan"]["name"] == "Max 20x" and st["plan"]["source"] == "user"
    assert len(outbox(home)) == 2                                 # the user's own plan change, nothing more
    PS.refresh(NOW + 180, login=login, windows={})                # a newer reading that disagrees: one more finding
    st = PS.refresh(NOW + 240, login=login, windows={})["status"]
    assert st["plan"]["name"] == "Max 5x" and st["plan"]["overridden"]["name"] == "Max 20x"
    assert len(outbox(home)) == 3


@pytest.mark.parametrize("typed", ["Max (5x)", "Claude Max 5x", "max_5x"])
def test_a_typed_name_for_the_same_tier_is_not_overridden(home, tmp_path, typed):
    PS.set_user(NOW - 60, name=typed, monthly_usd=90.0)
    st = PS.refresh(NOW, login=login_for(tmp_path, subscriptionType="max", planTier="max_5x"), windows={})["status"]
    assert "overridden" not in st["plan"] and st["price"]["monthly_usd"] == 90.0 and not outbox(home)


def test_a_finding_that_could_not_be_queued_is_tried_again(home, tmp_path, monkeypatch):
    login = login_for(tmp_path, subscriptionType="max", planTier="max_5x")
    PS.set_user(NOW - 60, name="Pro")
    fail, real = [True], PS._queue
    monkeypatch.setattr(PS, "_queue", lambda *a, **k: None if fail[0] else real(*a, **k))
    PS.refresh(NOW, login=login, windows={})
    assert PS.read(now=NOW)["override_noted"] is None
    fail[0] = False
    PS.refresh(NOW + 60, login=login, windows={})
    assert len(outbox(home)) == 1


def test_plan_set_name_alone_takes_the_tables_price_for_that_tier(home):
    PS.set_user(NOW - 60, name="Pro", monthly_usd=20.0)
    st = PS.set_user(NOW, name="Max 20x")["status"]
    assert st["price"]["monthly_usd"] == 200.0 and st["price"]["source"] == "derived"
    st = PS.set_user(NOW + 60, name="Pro", monthly_usd=17.0)["status"]      # a price given with the name stays
    assert st["price"]["monthly_usd"] == 17.0 and st["price"]["source"] == "user"
    st = PS.set_user(NOW + 120, bill_day=3)["status"]                       # another value leaves the price alone
    assert st["price"]["monthly_usd"] == 17.0
    st = PS.set_user(NOW + 180, name="Claude Pro")["status"]                # the same plan renamed keeps it too
    assert st["price"]["monthly_usd"] == 17.0 and st["price"]["source"] == "user"


def test_the_imported_plan_carries_its_own_date_and_loses_to_a_product_reading(home, tmp_path):
    home.mkdir(parents=True)
    (home / "subscription.json").write_text(json.dumps([{"from": "2026-01", "plan": "Pro", "monthly_usd": 20}]),
                                            encoding="utf-8")
    st = PS.read(now=NOW)
    assert st["plan"]["name"] == "Pro" and st["plan"]["as_of"] == "2026-01-01T00:00:00Z"
    st = PS.refresh(NOW, login=login_for(tmp_path, subscriptionType="max", planTier="max_20x"), windows={})["status"]
    assert st["plan"]["name"] == "Max 20x" and st["price"]["monthly_usd"] == 200.0
    assert st["plan"]["overridden"]["set_at"] == "2026-01-01T00:00:00Z"
    assert len(outbox(home)) == 1


def test_a_saved_sign_in_pass_from_before_the_plan_was_kept_is_asked_again(monkeypatch):
    old = {"ran": NOW - 60, "applies": True, "expires_at": NOW + 86400}           # no "plan" key at all
    asked = {"ran": NOW, "applies": True, "expires_at": NOW + 86400, "plan": {"subscription": "pro", "tier": "pro"}}
    monkeypatch.setattr(LW, "last_result", lambda now, max_age: dict(old))
    monkeypatch.setattr(LW, "read_login", lambda env=None, runner=None: dict(asked))
    assert PS.read_sign_in(NOW)["plan"] == {"subscription": "pro", "tier": "pro"}
    assert PS.read_sign_in(NOW, ask=False).get("plan") is None                    # the daily pass still asks nothing
    monkeypatch.setattr(LW, "last_result", lambda now, max_age: {**old, "plan": None})   # read, no plan: kept
    assert PS.read_sign_in(NOW)["ran"] == NOW - 60
