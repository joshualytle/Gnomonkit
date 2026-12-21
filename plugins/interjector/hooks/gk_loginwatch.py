"""The sign-in watch: when the Claude Code login reaches its hard time limit, warned of in good time, and a record
of every lapse.

A Claude.ai login (the subscription sign-in `/login` makes) has two times in Claude Code's credentials file
(`.credentials.json` in the Claude config folder, ~/.claude unless CLAUDE_CONFIG_DIR moves it), under
`claudeAiOauth`: `expiresAt`, the short-lived access token that renews itself, and `refreshTokenExpiresAt`, the
hard limit. Past the hard limit nothing renews: every session's next turn fails with "Login reached its time
limit · Please run /login", Remote Control drops ("OAuth token unavailable"), and sessions sit stopped until
someone signs in again. Signing in again sets a new hard limit.

What this module does:

- read_login() asks Claude Code first: `claude auth status` (v2.1.318 or later) gives the sign-in's end as a range
  ("Sign-in ends: between <date> and <date> (<later time>)") and whether it is still signed in. From its JSON only
  loggedIn, authMethod and loginExpiresAt are taken, from its text only that one line: the account, organisation
  and e-mail it also prints are dropped unread. Claude Code's own warning ("Your login expires in N days") shows
  only when someone starts a session by hand, so it never reaches an unattended background fleet: that is the
  gap this watch fills.
- With an older Claude Code, read_expiry() reads that ONE number from the credentials file and nothing else. The
  file also holds tokens and account details: they are parsed with the rest of the JSON, never kept, returned,
  logged or put in any error text; every failure is a fixed sentence. Another sign-in method (an API key, a
  long-lived token, Bedrock, Vertex, Foundry; a login kept in the macOS Keychain, so no file) is "not
  applicable", never an error.
- check() rates it by the EARLIER end date: ok, warn (within `login_warn_days`, default 7), urgent (within
  `login_urgent_days`, default 2) or expired, with the date and time in local time and numbered sign-in steps that
  work from where the user is.
- A lapse is recorded: when a pass first sees the login expired (the end date passed, or Claude Code says it is
  signed out), the lapse opens, from the end date (or the first session the caller found signed out); when a
  later pass sees a valid login it closes, with how long things were down. Sessions signed out while the login
  is valid open no lapse: they are the recovery's to wake. Each change is a JSON line in LOG_FILE.
- poll_rows() gives the scripted poll its (key, line) rows: warn and urgent repeat daily (keyed by the day); an
  open lapse is a held row (no wake: every session, the orchestrator's included, is signed out and cannot act,
  and a wake would end the poll that will see the sign-in come back); a closed lapse wakes once, with its times.

Settings: dispatch.login_watch (on/off), dispatch.login_warn_days, dispatch.login_urgent_days, from
GNOMONKIT_DISPATCH_LOGIN_* or the personal profile's [dispatch] table.

Two byte-identical copies ship, in plugins/core/hooks/ (`gnomonkit login status`) and plugins/interjector/hooks/
(the poll, the board, the health check, `dispatch.py login-recover`); a test fails when they differ. Standard
library only, no work at import time, and nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import gk_grants as G

DAY_S = 86400.0
CRED_FILE = ".credentials.json"
OAUTH_KEY = "claudeAiOauth"
EXPIRY_KEY = "refreshTokenExpiresAt"
MAX_BYTES = 1 << 20              # a credentials file larger than this is not read
DEFAULT_WARN_DAYS = 7
DEFAULT_URGENT_DAYS = 2
OK, WARN, URGENT, EXPIRED, NA, UNKNOWN = "ok", "warn", "urgent", "expired", "not applicable", "unknown"
KEY = "loginwatch|"              # the poll's key prefix
HELD_LAPSED = "held:loginwatch|lapsed:1"   # poll.HELD + this: the poll holds every wake while it stands
STATE_FILE = ("dispatch", "login-watch.json")
LOG_FILE = ("dispatch", "login-watch.log")
LAPSES_KEEP = 10
LOG_MAX_BYTES = 256_000

# Environment variables that mean Claude Code signs in some other way, so the Claude.ai login's limit does not apply.
OTHER_AUTH = (("ANTHROPIC_API_KEY", "an API key"),
              ("ANTHROPIC_AUTH_TOKEN", "an auth token"),
              ("CLAUDE_CODE_OAUTH_TOKEN", "a long-lived token (claude setup-token)"),
              ("CLAUDE_CODE_USE_BEDROCK", "Amazon Bedrock"),
              ("CLAUDE_CODE_USE_VERTEX", "Google Vertex AI"),
              ("CLAUDE_CODE_USE_FOUNDRY", "Microsoft Foundry"))
_FALSE = ("", "0", "false", "no", "off")


# ---- files -----------------------------------------------------------------------------------------------------
def credentials_path(env=None) -> str:
    env = os.environ if env is None else env
    raw = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    base = os.path.expanduser(raw) if raw else os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(base, CRED_FILE)


def state_path() -> str:
    return os.path.join(G.gnomonkit_home(), *STATE_FILE)


def log_path() -> str:
    return os.path.join(G.gnomonkit_home(), *LOG_FILE)


def load_state(path: str | None = None) -> dict:
    try:
        with open(path or state_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict, path: str | None = None) -> bool:
    path = path or state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1, sort_keys=True)
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError):
        return False


def log(event: dict, now: float | None = None) -> None:
    """One JSON line in LOG_FILE (cut back to its newer half past LOG_MAX_BYTES). Never raises."""
    now = time.time() if now is None else now
    path = log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            if os.path.getsize(path) > LOG_MAX_BYTES:
                with open(path, "rb") as fh:
                    fh.seek(-LOG_MAX_BYTES // 2, 2)
                    keep = fh.read().split(b"\n", 1)[-1]
                with open(path, "wb") as fh:
                    fh.write(keep)
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": iso(now), **event}, ensure_ascii=False, sort_keys=True) + "\n")
    except (OSError, TypeError, ValueError):
        pass


# ---- times -----------------------------------------------------------------------------------------------------
def iso(t: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if isinstance(t, (int, float)) else None


def local_when(t: float | None) -> str:
    """'Fri 2027-01-01 08:06 local time'; 'an unknown time' when it can't be shown."""
    try:
        return time.strftime("%a %Y-%m-%d %H:%M", time.localtime(t)) + " local time" if t is not None \
            else "an unknown time"
    except (OSError, OverflowError, ValueError, TypeError):
        return "an unknown time"


def span(seconds: float) -> str:
    m = int(max(0.0, seconds) // 60)
    d, rest = divmod(m, 1440)
    h, mins = divmod(rest, 60)
    if d:
        return "%d day%s %d h" % (d, "" if d == 1 else "s", h)
    return "%d h %d min" % (h, mins) if h else "%d min" % mins


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


# ---- settings --------------------------------------------------------------------------------------------------
def _profile_dispatch() -> dict:
    try:
        with open(G._personal_profile(), encoding="utf-8-sig") as fh:
            t = G.parse_toml(fh.read()).get("dispatch")
        return t if isinstance(t, dict) else {}
    except Exception:  # noqa: BLE001 - no profile or a broken one: the defaults
        return {}


def _number(v, lo: float, hi: float):
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        return None
    return float(v)


def settings(env=None, table: dict | None = None) -> dict:
    """{"on", "warn_days", "urgent_days"}: GNOMONKIT_DISPATCH_LOGIN_* over the profile's [dispatch] table over the
    defaults. A value that doesn't fit is ignored; urgent never exceeds warn."""
    env = os.environ if env is None else env
    table = _profile_dispatch() if table is None else table

    def pick(name):
        raw = (env.get("GNOMONKIT_DISPATCH_" + name.upper()) or "").strip()
        return raw if raw else table.get(name)

    on_raw = pick("login_watch")
    on = True if on_raw is None else (on_raw if isinstance(on_raw, bool) else str(on_raw).strip().lower() not in _FALSE)
    warn = _number(pick("login_warn_days"), 0.5, 60)
    warn = DEFAULT_WARN_DAYS if warn is None else warn
    urgent = _number(pick("login_urgent_days"), 0, 60)
    urgent = DEFAULT_URGENT_DAYS if urgent is None else urgent
    return {"on": bool(on), "warn_days": warn, "urgent_days": min(urgent, warn)}


# ---- the one number --------------------------------------------------------------------------------------------
def other_method(env=None) -> str | None:
    """Why the Claude.ai login does not apply here (another sign-in method is set), else None."""
    env = os.environ if env is None else env
    for var, what in OTHER_AUTH:
        if str(env.get(var) or "").strip().lower() not in _FALSE:
            return "Claude Code signs in with %s here (%s is set)" % (what, var)
    return None


def _expiry_of(raw: bytes):
    """(seconds or None, why). Takes the one number; the parsed document is dropped before this returns, and no
    text from it is ever part of `why`."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return None, "the sign-in file is not readable JSON"
    oauth = data.get(OAUTH_KEY) if isinstance(data, dict) else None
    v = oauth.get(EXPIRY_KEY) if isinstance(oauth, dict) else None
    has_oauth = isinstance(oauth, dict)
    del data, oauth
    if not has_oauth:
        return None, "the sign-in file holds no Claude.ai login (another sign-in method)"
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        return None, "the Claude.ai login in the sign-in file has no hard time limit on record"
    return (float(v) / 1000.0 if v > 1e11 else float(v)), ""


def read_expiry(path: str | None = None, env=None) -> dict:
    """{"applies": True|False|None, "expires_at": seconds|None, "why": text}. applies False: not applicable (another
    sign-in method, no sign-in file, no Claude.ai login in it); None: it applies but can't be read now. Only the
    hard limit is read: nothing else from the file reaches the result, a log or an error."""
    why = other_method(env)
    if why:
        return {"applies": False, "expires_at": None, "why": why}
    path = path or credentials_path(env)
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return {"applies": None, "expires_at": None, "why": "the sign-in file is too large to be one"}
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except FileNotFoundError:
        mac = " (on macOS Claude Code keeps the login in the Keychain, where this watch does not look)" \
            if sys.platform == "darwin" else ""
        return {"applies": False, "expires_at": None, "why": "no sign-in file" + mac}
    except OSError:
        return {"applies": None, "expires_at": None, "why": "the sign-in file could not be read"}
    try:
        expires, why = _expiry_of(raw)
    finally:
        del raw
    if expires is None:
        applies = None if "not readable" in why or "no hard time limit" in why else False
        return {"applies": applies, "expires_at": None, "why": why}
    return {"applies": True, "expires_at": expires, "why": ""}


_ISO = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z")
_RANGE = re.compile(r"between (\d{4}-\d\d-\d\d) and (\d{4}-\d\d-\d\d)")
_METHOD = re.compile(r"^[A-Za-z0-9._ -]{1,40}$")


def _iso_epoch(v) -> float | None:
    import calendar
    m = _ISO.search(v) if isinstance(v, str) else None
    if not m:
        return None
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) + float(m.group(2) or 0)


def _local_day_start(day: str) -> float | None:
    try:
        return time.mktime(time.strptime(day, "%Y-%m-%d"))
    except (ValueError, OverflowError):
        return None


def parse_sign_in(line: str) -> dict:
    """Claude Code's `Sign-in ends:` line: {"earliest", "latest", "phrase"} (seconds or None). The earlier date is
    taken from the start of that local day, so a warning is never late."""
    out = {"earliest": None, "latest": _iso_epoch(line), "phrase": None}
    m = _RANGE.search(line or "")
    if m:
        out["earliest"] = _local_day_start(m.group(1))
    low = (line or "").lower()
    for p in ("may have ended", "any day now"):
        if p in low:
            out["phrase"] = p
    return out


def _run_claude(argv, timeout: float = 30.0) -> str | None:
    """stdout of `claude <argv>`, hidden; None when it can't run, or fails with nothing on stdout (a
    signed-out `auth status` may exit non-zero and still print its answer, which is read)."""
    import subprocess
    cmd = G.claude_command()
    if not cmd:
        return None
    try:
        r = subprocess.run([*cmd, *argv], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 or (r.stdout or "").strip() else None


def from_cli(runner=None) -> dict | None:
    """The sign-in's end from Claude Code itself (`claude auth status`, v2.1.318 or later): no credentials file is
    touched. From the JSON only loggedIn, authMethod, loginExpiresAt and the plan (subscriptionType and planTier,
    each a short token, for the plan status file) are taken; from the text only the `Sign-in ends:` line. Everything
    else the command prints (account, organisation, e-mail) is dropped unread. None when the command gives neither."""
    runner = runner or _run_claude
    logged_in = method = latest = plan = None
    raw = runner(["auth", "status", "--json"])
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        d = None
    if isinstance(d, dict):
        logged_in = d.get("loggedIn") if isinstance(d.get("loggedIn"), bool) else None
        m = d.get("authMethod")
        method = m.strip() if isinstance(m, str) and _METHOD.match(m.strip()) else None
        latest = _iso_epoch(d.get("loginExpiresAt"))
        plan = _plan_of(d)
    del raw, d
    raw = runner(["auth", "status", "--text"])
    line = next((x.strip() for x in (raw or "").splitlines() if x.strip().lower().startswith("sign-in")), "")
    del raw
    got = parse_sign_in(line) if line else {"earliest": None, "latest": None, "phrase": None}
    latest = got["latest"] or latest
    if logged_in is None and method is None and latest is None and not got["phrase"]:
        return None
    if method and "claude.ai" not in method.lower() and logged_in is not False:
        return {"applies": False, "expires_at": None, "earliest": None, "logged_in": logged_in, "phrase": None,
                "source": "claude auth status", "why": "Claude Code signs in with %s here, not a Claude.ai login" % method}
    if latest is None and logged_in is not False and not got["phrase"]:
        return None
    return {"applies": True, "expires_at": latest, "earliest": got["earliest"] or latest, "logged_in": logged_in,
            "phrase": got["phrase"], "source": "claude auth status", "why": "", "plan": plan}


_PLAN_TOKEN = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


def _plan_of(d: dict) -> dict | None:
    """{"subscription", "tier"} from `claude auth status --json` (subscriptionType, planTier), each a short token
    in lower case; None when neither is there."""
    out = {}
    for key, name in (("subscriptionType", "subscription"), ("planTier", "tier")):
        v = d.get(key)
        out[name] = v.strip().lower() if isinstance(v, str) and _PLAN_TOKEN.match(v.strip()) else None
    return out if out["subscription"] or out["tier"] else None


def read_login(path: str | None = None, env=None, runner=None, cli: bool = True) -> dict:
    """The sign-in's end: Claude Code's own `claude auth status` first, else the one number in the credentials file
    (older Claude Code). Another sign-in method in the environment is "not applicable" before either is read."""
    why = other_method(env)
    if why:
        return {"applies": False, "expires_at": None, "earliest": None, "logged_in": None, "phrase": None,
                "source": "environment", "why": why}
    got = from_cli(runner) if cli else None
    if got is not None:
        return got
    r = read_expiry(path, env)
    return {**r, "earliest": r.get("expires_at"), "logged_in": None, "phrase": None, "source": "credentials file"}


def file_changed_at(path: str | None = None, env=None) -> float | None:
    """When the sign-in file was last written (a new sign-in writes it); None when unknown."""
    try:
        return os.path.getmtime(path or credentials_path(env))
    except OSError:
        return None


# ---- rating ----------------------------------------------------------------------------------------------------
def level(got: dict, now: float, warn_days: float, urgent_days: float) -> str:
    """ok, warn, urgent or expired from read_login()'s answer; unknown when it gives no time. Rated by the EARLIER
    end date (Claude Code may end the sign-in any time between the two): expired once Claude Code says the login
    is gone (loggedIn false, "may have ended") or the later date has passed; urgent from the earlier date on."""
    if got.get("applies") is False:
        return NA
    latest = got.get("expires_at")
    earliest = got.get("earliest") if isinstance(got.get("earliest"), (int, float)) else latest
    if got.get("logged_in") is False or got.get("phrase") == "may have ended" or (
            isinstance(latest, (int, float)) and now >= latest):
        return EXPIRED
    if not isinstance(earliest, (int, float)):
        return UNKNOWN
    left = earliest - now
    if got.get("phrase") == "any day now" or left <= urgent_days * DAY_S:
        return URGENT
    if left <= warn_days * DAY_S:
        return WARN
    return OK


def steps(lapsed: bool = False, orchestrator: str | None = None) -> list:
    """The numbered sign-in steps, from wherever the user is."""
    who = ("the orchestrator session (%s)" % orchestrator) if orchestrator else "the orchestrating session"
    out = ["At the computer: in any Claude Code session type /login (or in any terminal run: claude auth login) and "
           "finish the sign-in in the browser page it opens.",
           "From the phone: open any session in the Claude app and send /login; if it cannot open the sign-in page "
           "there, do step 1 at the computer" + ("." if lapsed else " before the time above."),
           "Check: `gnomonkit login status` shows a later date."]
    if lapsed:
        out.append("If %s does not say within a few minutes that it is waking the stopped sessions, send it any "
                   "message (for example: signed in): it wakes every session the lapse stopped." % who)
    return ["%d. %s" % (i, s) for i, s in enumerate(out, 1)]


def _deadline(r: dict):
    e = r.get("earliest")
    return e if isinstance(e, (int, float)) else r.get("expires_at")


def headline(r: dict) -> str:
    lv, at, now = r.get("state"), _deadline(r), r["ran"]
    if lv == NA:
        return "sign-in: not applicable (%s)" % r.get("why")
    if lv == UNKNOWN:
        return "sign-in: its time limit is unknown (%s)" % (r.get("why") or "Claude Code gave no end date")
    if lv == EXPIRED:
        return ("sign-in: LAPSED: the Claude login has reached its time limit%s; every session is stopped until "
                "you sign in again" % (" (%s)" % local_when(r.get("expires_at")) if r.get("expires_at") else ""))
    rng = ""
    if isinstance(r.get("expires_at"), (int, float)) and isinstance(r.get("earliest"), (int, float)) \
            and r["expires_at"] - r["earliest"] > 3600:
        rng = " (Claude Code may end it any time from then until %s)" % local_when(r["expires_at"])
    if lv == URGENT:
        when = "any time now" if now >= at else "%s (in %s)" % (local_when(at), span(at - now))
        return ("sign-in: BROKEN SOON: the Claude login can end %s%s, and every session stops then: sign in again "
                "now" % (when, rng))
    left = (at - now) / DAY_S
    if lv == WARN:
        return ("sign-in: the Claude login can end from %s (in %.0f day%s)%s: sign in again before then, at a time "
                "that suits you" % (local_when(at), left, "" if round(left) == 1 else "s", rng))
    return "sign-in: valid; it can end from %s (%.0f days left)" % (local_when(at), left)


# ---- one pass --------------------------------------------------------------------------------------------------
CLI_EVERY_S = 1800.0           # Claude Code is asked this often while nothing is close; every pass when it is


def _read_cached(st: dict, now: float, path, env, runner, cli: bool) -> dict:
    """Only Claude Code's answer is kept between passes (the file is cheap to read), and only while nothing is close
    and the sign-in file has not been written since (a new sign-in writes it)."""
    prev = st.get("read") if isinstance(st.get("read"), dict) else None
    hot = st.get("lapse") or (st.get("result") or {}).get("state") in (URGENT, EXPIRED, UNKNOWN)
    changed = file_changed_at(path, env)
    if prev and not hot and cli and isinstance(prev.get("at"), (int, float)) and 0 <= now - prev["at"] < CLI_EVERY_S \
            and (prev.get("got") or {}).get("source") == "claude auth status" and other_method(env) is None \
            and not (isinstance(changed, (int, float)) and changed > prev["at"]):
        got = dict(prev.get("got") or {})
        if got:
            return got
    got = read_login(path, env, runner, cli)
    st["read"] = {"at": now, "got": {k: got.get(k) for k in ("applies", "expires_at", "earliest", "logged_in", "phrase",
                                                             "source", "why", "plan")}}
    return got


def check(now: float | None = None, path: str | None = None, env=None, state: dict | None = None,
          save: bool = True, signed_out=None, conf: dict | None = None, orchestrator: str | None = None,
          runner=None, cli: bool = True, fresh: bool = False) -> dict:
    """One pass. `signed_out`: the sessions the caller found signed out ([{"session", "name", "at"}]). They date a
    lapse Claude Code reports with no end date (signed out early); they never open one while the login is valid
    (an old signed-out session is recovery's to wake, and an open lapse holds every wake). Returns the result (also kept as
    state["result"]); updates the state's lapse record, saved unless `save` is False. `fresh` asks Claude Code now
    instead of using a read from the last CLI_EVERY_S."""
    now = time.time() if now is None else now
    conf = settings(env) if conf is None else conf
    st = load_state() if state is None else state
    if fresh:
        st.pop("read", None)
    got = _read_cached(st, now, path, env, runner, cli)
    lv = level(got, now, conf["warn_days"], conf["urgent_days"])
    signed = [s for s in (signed_out or []) if isinstance(s, dict)]
    lapse = st.get("lapse") if isinstance(st.get("lapse"), dict) else None
    ended = None
    exp = got.get("expires_at")
    if lapse is None and lv == EXPIRED:
        times = [float(s["at"]) for s in signed if isinstance(s.get("at"), (int, float))]
        start = exp if isinstance(exp, (int, float)) and exp <= now else (min(times) if times else now)
        cause = "the end date passed" if isinstance(exp, (int, float)) and exp <= now else "Claude Code says signed out"
        lapse = {"start": start, "seen": now, "expiry": exp, "cause": cause, "sessions": len(signed)}
        st["lapse"] = lapse
        log({"event": "lapse started", "since": iso(start), "cause": cause, "sessions": len(signed)}, now)
    elif lapse is not None:
        lapse["sessions"] = max(int(lapse.get("sessions") or 0), len(signed))
        if lv in (OK, WARN, URGENT, NA):
            changed = file_changed_at(path, env)
            end = changed if isinstance(changed, (int, float)) and lapse["start"] < changed <= now else now
            ended = {"start": lapse["start"], "end": end, "noticed": now, "cause": lapse.get("cause"),
                     "sessions": lapse.get("sessions") or 0, "down": span(end - lapse["start"]),
                     "until": exp if lv != NA else None}
            st["lapses"] = ([x for x in st.get("lapses") or [] if isinstance(x, dict)] + [ended])[-LAPSES_KEEP:]
            st.pop("lapse", None)
            lapse = None
            log({"event": "lapse ended", "since": iso(ended["start"]), "back": iso(ended["end"]),
                 "down": ended["down"], "sessions": ended["sessions"]}, now)
    st["expiry"] = exp
    dl = got.get("earliest") if isinstance(got.get("earliest"), (int, float)) else exp
    result = {"ran": now, "state": lv, "applies": got.get("applies"), "expires_at": exp, "earliest": dl,
              "source": got.get("source"), "why": got.get("why") or "",
              "plan": got.get("plan") if isinstance(got.get("plan"), dict) else None,
              "expires_local": local_when(exp) if exp is not None else None,
              "earliest_local": local_when(dl) if dl is not None else None,
              "days_left": round((dl - now) / DAY_S, 1) if isinstance(dl, (int, float)) else None,
              "warn_days": conf["warn_days"], "urgent_days": conf["urgent_days"],
              "lapse": dict(lapse) if lapse else None, "ended_lapse": ended,
              "lapses": list(st.get("lapses") or [])[-3:],
              "signed_out": [{"session": s.get("session"), "name": s.get("name"), "at": s.get("at")} for s in signed]}
    result["text"] = headline(result)
    result["steps"] = steps(lapsed=lv == EXPIRED or lapse is not None, orchestrator=orchestrator) \
        if lv in (WARN, URGENT, EXPIRED) or lapse else []
    st["result"] = result
    if save:
        save_state(st)
    return result


def lapse_line(ended: dict) -> str:
    n = int(ended.get("sessions") or 0)
    return ("sign-in: the login lapsed at %s and was back by %s (%s down)%s; it now runs until %s"
            % (local_when(ended.get("start")), local_when(ended.get("end")), ended.get("down"),
               "; %d session%s %s stopped by it" % (n, "" if n == 1 else "s", "was" if n == 1 else "were") if n else "",
               local_when(ended.get("until")) if ended.get("until") else "an unknown time"))


def poll_rows(result: dict | None) -> list:
    """(key, line) rows for the orchestrator's poll: warn and urgent keyed by the expiry and the day, so they come
    back every day; an open lapse held (no wake, see the module text); a closed lapse once."""
    if not isinstance(result, dict):
        return []
    out = []
    lv, exp = result.get("state"), _deadline(result)
    day = _day(float(result.get("ran") or time.time()))
    steps_text = (" Steps: " + " ".join(result.get("steps") or [])) if result.get("steps") else ""
    if lv in (WARN, URGENT) and isinstance(exp, (int, float)):
        out.append(("%s%s|%d|%s" % (KEY, lv, int(exp), day),
                    result["text"] + ". Put it at the top of the owner page with these steps." + steps_text))
    if lv == EXPIRED or result.get("lapse"):
        out.append((HELD_LAPSED, result["text"]))
    ended = result.get("ended_lapse")
    if isinstance(ended, dict):
        out.append(("%slapse|%d" % (KEY, int(ended.get("start") or 0)), lapse_line(ended)))
    return out


def last_result(now: float | None = None, max_age_s: float = 6 * 3600.0) -> dict | None:
    """The poll's last saved pass while it is this recent, else None."""
    now = time.time() if now is None else now
    r = load_state().get("result")
    if not isinstance(r, dict) or not isinstance(r.get("ran"), (int, float)) or now - r["ran"] > max_age_s:
        return None
    return r


def needs_attention(result: dict | None) -> bool:
    """True when the user must act soon: urgent, lapsed, or sessions still signed out."""
    if not isinstance(result, dict):
        return False
    rec = result.get("recovery") if isinstance(result.get("recovery"), dict) else {}
    return result.get("state") in (URGENT, EXPIRED) or bool(result.get("lapse")) or bool(
        rec.get("still_signed_out") or rec.get("unverified") or rec.get("signed_out"))
