#!/usr/bin/env python3
"""The preference reader: what a user decided, and what is only a default (design: docs/specs/2026-11-29-preferences-design.md).

Build part 1 is read-only. It reads the sources that exist today (the personal profile, the machine profile,
the plan status file, the limit-orders switch, plugin options and environment names) with the design's
precedence, and answers three questions without changing anything:

    get(key)      a Value: the value, where it came from, and whether anyone decided it
    explain(key)  the one sentence an agent says about a key the user has not decided
    check()       unknown keys, values that do not fit, looser overrides that are ignored, a file that cannot be read

and, for the migration to come, `migrate_report()`: what the first run would import and which keys it does
not know. It writes nothing. No component reads its settings through here yet: that moves in later parts.

Never raises: a file that cannot be read gives the defaults (for a user-tier key with a strictest value, the
strictest) and a reported problem. Standard library only; the interjector carries a byte-identical copy
(a test keeps them identical), so this module imports only its siblings.

The rule for this part: nothing has moved onto the reader, so get() reports the value the real component
uses today, source by source, in that component's own order. Most keys use the order override (plugin option,
then environment name) > profile > default; a few have their own (the session cap, the limit-orders switch, the
guard levels, the memory features, the backends and hosts lists), copied from the component that reads them and
checked against it by tests/test_prefs_parity.py. What a later part will change is reported separately: on a
user-tier key an override that is looser than the stored value (or the default) is in use today and is listed
as `looser` ("will be ignored once the readers move"); it never changes the value.

A value that does not fit its kind is reported and the default is shown. Values of keys that can carry a
credential (commands, addresses, tokens, a path with a query part) are masked wherever they are shown.
"""
from __future__ import annotations

import json
import os
import re
import time

import gk_planstatus as PS
import gk_prefs_catalogue as K

# ---- names the catalogue renamed or folded; the old profile spelling is still read -----------------------
PROFILE_NAME = {"projects.paused": "dispatch.paused_projects", "autonomy.revive": "dispatch.revive"}
# old key -> (new key, what it becomes). Reported once as folded; the old file is never rewritten.
FOLDED = {"dispatch.turn_end_nudge": "blocks.turn_end_nudge"}
# profile keys the migration knows and does not carry over, and why
LEFT_OUT = {
    "dispatch.board_token": "the board's token lives in its own file; a value here is ignored",
    "acknowledged.disclaimer": "a record, not a preference; it moves to the state file",
    "delivery.ci_runner_projects": "folds into the CI-runner store",
}
_TRUE, _FALSE = ("true", "yes", "on", "1"), ("false", "no", "off", "0")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ADO = re.compile(r"dev\.azure\.com/[A-Za-z0-9][A-Za-z0-9._-]*/[^/#?\s]+$", re.I)
_WINDOW = re.compile(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")
_INF = float("inf")


# ---- the answer ------------------------------------------------------------------------------------------
class Value:
    """What one preference is right now. source: default, imported (a value in an existing profile or state
    file), override:<NAME> (a plugin option or environment name), or unknown (not a preference)."""

    __slots__ = ("key", "value", "source", "set_by", "set_at", "decided", "problem", "looser")

    def __init__(self, key, value, source="default", set_by=None, set_at=None, problem=None):
        self.key, self.value, self.source, self.set_by, self.set_at = key, value, source, set_by, set_at
        self.decided = source not in ("default", "unknown")
        self.problem = problem
        self.looser = None      # on a user-tier key: the override in use is looser than the stored value or default

    def as_dict(self, mask: bool = True) -> dict:
        """A plain dict; the value is masked for a key that can carry a credential unless mask is False."""
        d = {s: getattr(self, s) for s in self.__slots__}
        if mask:
            d["value"] = display_value(self.key, self.value)
        return d

    def __repr__(self) -> str:
        return "Value(%r, %r, %s)" % (self.key, self.value, self.source)


def _iso(epoch) -> str | None:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def show(v) -> str:
    """A value as a person reads it."""
    if v is None or v == "" or v == () or v == []:
        return "none"
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) if not isinstance(x, dict) else "{%s}" % x.get("name", "...") for x in v)
    return str(v)


# ---- values that can carry a credential ------------------------------------------------------------------
HIDDEN = "(set, hidden)"
# key words: a command, an address or a token is hidden whole
_SENSITIVE_WORDS = ("command", "hosts", "token", "secret", "password", "passwd", "credential", "apikey", "api_key",
                    "url", "address", "webhook")
_SECRET_TEXT = (
    re.compile(r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[baprse]-|xapp-|sk-ant-|sk-|npm_|hf_|AKIA|ASIA|AIza)[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\s*[=:]\s*\S+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
_URL_USER = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,20}://)[^\s/@]+@")
_QUERY = re.compile(r"\?\S*")


def sensitive(key: str) -> bool:
    """Whether the key's value is hidden whole wherever it is shown: its name says command, address or token."""
    k = key.lower()
    return any(w in k for w in _SENSITIVE_WORDS)


def mask_text(s: str) -> str:
    """`s` with anything that looks like a credential, a user:password@ in a URL or a query string replaced."""
    if not isinstance(s, str) or not s:
        return s
    out = s
    try:
        from gnomonkit_cmds import _scrub        # core's full rule set, when this copy can reach it
        out = _scrub.scrub(out)
    except Exception:  # noqa: BLE001 - the local rules below always run
        pass
    for rx in _SECRET_TEXT:
        out = rx.sub("[hidden]", out)
    out = _URL_USER.sub(r"\1[hidden]@", out)
    return _QUERY.sub("?[hidden]", out)


def display_text(key: str, v) -> str:
    """A value as a person reads it, masked."""
    return show(display_value(key, v))


def display_value(key: str, v):
    """The value as it may be shown or printed: hidden whole for a key that can carry a credential (when it is
    set), otherwise with credential-looking text masked."""
    if v is None or v == "" or v == () or v == []:
        return v
    if sensitive(key):
        return HIDDEN
    if isinstance(v, str):
        return mask_text(v)
    if isinstance(v, (list, tuple)):
        return [display_value(key, x) if isinstance(x, str) else x for x in v]
    return v


# ---- reading files ----------------------------------------------------------------------------------------
def _parse_toml(text: str) -> dict:
    """tomllib on 3.11+; below that core's fuller reader when it can be imported, else grants' narrower one
    (a value it cannot read is a reported problem, never a crash)."""
    try:
        import tomllib
        return tomllib.loads(text)
    except ModuleNotFoundError:
        pass
    return _fallback_parse(text)


def _fallback_parse(text: str) -> dict:
    try:
        from gnomonkit_cmds import _common as C
        return C._fallback_loads(text)
    except ImportError:
        pass
    import gk_grants
    return gk_grants._small_toml(text)


def _read_file(path: str):
    """(text, mtime, problem): text None with a problem when the file exists but cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None, None, None            # not there: not a problem
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return fh.read(), st.st_mtime, None
    except (OSError, UnicodeDecodeError) as e:
        return None, st.st_mtime, "cannot read %s: %s" % (path, type(e).__name__)


def _has_bom(path: str) -> bool:
    """Whether the file starts with a UTF-8 byte-order mark (some readers cope with one, the naming module's
    plain utf-8 read does not)."""
    try:
        with open(path, "rb") as fh:
            return fh.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


class _File:
    __slots__ = ("path", "data", "mtime", "problem", "exists", "bom")

    def __init__(self, path, kind="toml"):
        self.path, self.data, self.problem = path, None, None
        self.bom = _has_bom(path)
        text, self.mtime, self.problem = _read_file(path)
        self.exists = text is not None or self.problem is not None
        if text is None:
            return
        try:
            data = _parse_toml(text) if kind == "toml" else json.loads(text)
        except Exception as e:  # noqa: BLE001 - a broken file is reported, never raised
            self.problem = "cannot parse %s: %s" % (path, str(e)[:120] or type(e).__name__)
            return
        if kind == "toml" and not isinstance(data, dict):
            self.problem = "%s is not a TOML document" % path
            return
        self.data = data


def gnomonkit_home(env=None) -> str:
    env = os.environ if env is None else env
    raw = (env.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def profile_path(env=None, home=None) -> tuple:
    """(path, why): the personal profile, found in the order core's reader uses: the plugin option; the
    option as the profile hook recorded it in the onboarding record; GNOMONKIT_PERSONAL_PROFILE; then
    <home>/personal.toml."""
    env = os.environ if env is None else env
    home = home or gnomonkit_home(env)
    p = (env.get("CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE") or "").strip()
    if p:
        return os.path.expanduser(p), "plugin option personal_profile"
    rec = _File(os.path.join(home, "onboarding.json"), "json").data
    rec = rec.get("profile_option") if isinstance(rec, dict) else None
    if isinstance(rec, str) and rec.strip():
        return os.path.expanduser(rec.strip()), "plugin option personal_profile (recorded at session start)"
    p = (env.get("GNOMONKIT_PERSONAL_PROFILE") or "").strip()
    if p:
        return os.path.expanduser(p), "GNOMONKIT_PERSONAL_PROFILE"
    return os.path.join(home, "personal.toml"), "default location"


def _lookup(data, dotted: str):
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None, False
        cur = cur[part]
    return cur, True


# ---- values ------------------------------------------------------------------------------------------------
def _words(v):
    return v.strip().lower() if isinstance(v, str) else v


def normalise(p, raw, from_text: bool = False):
    """(value, problem): `raw` as the preference's kind wants it. problem is None when it fits."""
    k = p.kind
    if isinstance(raw, str) and from_text and k in ("list",) and raw.strip().startswith("["):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None, "not a valid list"
    if k == "bool":
        if isinstance(raw, bool):
            return raw, None
        w = _words(raw)
        if w in _TRUE:
            return True, None
        if w in _FALSE:
            return False, None
        return None, "not yes or no"
    if k in ("int", "number"):
        if isinstance(raw, bool):
            return None, "not a number"
        if isinstance(raw, str):
            try:
                raw = float(raw.strip()) if "." in raw else int(raw.strip())
            except ValueError:
                return None, "not a number"
        if not isinstance(raw, (int, float)):
            return None, "not a number"
        if k == "int":
            if isinstance(raw, float):
                if raw != int(raw):
                    return None, "not a whole number"
                raw = int(raw)
        return raw, None
    if k == "choice":
        w = _words(raw)
        if isinstance(w, str) and w in p.choices:
            return w, None
        return None, "not one of: %s" % ", ".join(p.choices)
    if k == "list":
        if isinstance(raw, str):
            return tuple(x.strip() for x in raw.split(",") if x.strip()), None
        if isinstance(raw, (list, tuple)):
            return tuple(raw), None
        return None, "not a list"
    if k in ("text", "path", "repo", "tracker", "window"):
        if not isinstance(raw, str):
            return None, "not text"
        s = raw.strip()
        if k == "repo" and s and not _REPO.match(s):
            return None, "not owner/name"
        if k == "tracker" and s and not (_REPO.match(s) or _ADO.search(s)):
            return None, "not owner/name or an Azure DevOps project"
        if k == "window" and s and not _WINDOW.match(s):
            return None, "not a time range like 22:00-07:00"
        return s, None
    return raw, None


def _strictness(p, v):
    """A number that is lower for a stricter value, or None when the direction cannot compare it."""
    st = p.stricter
    try:
        if isinstance(st, tuple):
            return st.index(v)
        if st == "lower":
            return v if v > 0 else _INF       # 0 means no limit: the loosest
        if st == "higher":
            return -v
    except (ValueError, TypeError):
        return None
    return None


# the keys whose real reader opens the personal profile as utf-8-sig, so a byte-order mark is no error there (the
# grants guard's projects root and the blocks reader); every other reader opens it as plain utf-8 and gets the default
BOM_TOLERANT = {"projects.root"}

# keys whose real reader accepts a profile value as text only (a TOML list there is ignored today)
STRING_ONLY = {"dispatch.plan_projects"}


def _as_strict_or_looser(p, override, stored) -> bool:
    """Whether `override` may stand in for `stored` on a user-tier key: at least as strict."""
    if override == stored:
        return True
    if p.stricter == "superset":
        try:
            return set(override) >= set(stored)
        except TypeError:
            return False
    a, b = _strictness(p, override), _strictness(p, stored)
    return a is not None and b is not None and a <= b


def _strictest(p):
    """The strictest value of a user-tier key whose strictness is an ordered list of values; else None."""
    return p.stricter[0] if isinstance(p.stricter, tuple) and p.stricter else None


def _cap_of(raw, default=8) -> int:
    try:
        v = int(float(str(raw))) if raw not in (None, "") else default
    except (TypeError, ValueError, OverflowError):
        return default
    return v if v >= 0 else default       # a negative is a mistake, not "no cap"


def _v_max_sessions(r: "Reader", p, default) -> Value:
    """dispatch.max_sessions(): a person reads the plugin option, else GNOMONKIT_DISPATCH_MAX, else 8; an agent
    reads the cap saved in the user's settings file (the plugin's option there, else the env block) and may only
    lower it with the environment."""
    key = p.key
    env_name = "GNOMONKIT_DISPATCH_MAX"
    if r._is_restricted():
        cfg = r._claude_settings()
        saved, src = _cap_of(None, default), None
        pcs = cfg.get("pluginConfigs")
        for k, v in sorted((pcs if isinstance(pcs, dict) else {}).items()):
            o = v.get("options") if isinstance(v, dict) else None
            opt = o.get("max_sessions") if isinstance(o, dict) else None
            if str(k).startswith("interjector@") and isinstance(opt, (str, int, float)) \
                    and not isinstance(opt, bool) and str(opt).strip():
                saved, src = _cap_of(str(opt).strip()), "settings file option"
                break
        else:
            try:
                e = cfg.get("env")
                raw = e.get("GNOMONKIT_DISPATCH_MAX") if isinstance(e, dict) else None
                if isinstance(raw, (str, int, float)) and not isinstance(raw, bool) and str(raw).strip():
                    float(str(raw).strip())
                    saved, src = _cap_of(str(raw).strip()), "settings file env"
            except (ValueError, AttributeError, OverflowError):
                pass
        env = (r.env.get(env_name) or "").strip()
        if env:
            v = _cap_of(env, saved)
            if saved and (v == 0 or v > saved):
                return Value(key, saved, "imported" if src else "default", "imported" if src else None)
            return Value(key, v, "override:" + env_name, "override")
        return Value(key, saved, "imported" if src else "default", "imported" if src else None)
    for name in ("CLAUDE_PLUGIN_OPTION_MAX_SESSIONS", env_name):
        raw = (r.env.get(name) or "").strip()
        if raw:
            try:
                v = int(float(raw))
            except (ValueError, OverflowError):
                return Value(key, default, "default")
            return Value(key, v if v >= 0 else default, "override:" + name, "override")
    return Value(key, default, "default")


def _v_limit_orders(r: "Reader", p, default) -> Value:
    """gk_usage.orders(): no file is on; any file that exists is the owner's switch (set), read from its `on`; a
    file that cannot be read is off."""
    path = os.path.join(r.home, "usage-orders.json")
    try:
        st = os.stat(path)
    except OSError:
        return Value(p.key, True, "default")
    at = _iso(st.st_mtime)
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception:  # noqa: BLE001
        return Value(p.key, False, "imported", "imported", at, "cannot read %s; off, as the guard reads it" % path)
    if not isinstance(d, dict):
        return Value(p.key, False, "imported", "imported", at)
    return Value(p.key, d.get("on") is True, "imported", "imported", at)


def _json_or_profile(r: "Reader", p, name: str):
    """(value, source, problem) of a JSON-list setting: the environment variable (JSON), else the profile's
    [dispatch] table."""
    raw = (r.env.get("GNOMONKIT_DISPATCH_" + name.upper()) or "").strip()
    if raw:
        try:
            return json.loads(raw), "override:GNOMONKIT_DISPATCH_" + name.upper(), None
        except ValueError:
            return None, "override:GNOMONKIT_DISPATCH_" + name.upper(), "GNOMONKIT_DISPATCH_%s is not JSON" % name.upper()
    return r._profile_dispatch().get(name), "imported", None


def _v_alert_command(r: "Reader", p, default) -> Value:
    v, src, problem = _json_or_profile(r, p, "alert_command")
    if problem:
        return Value(p.key, (), src, "override", None, problem)
    if v is None:
        return Value(p.key, default, "default")
    ok = isinstance(v, list) and v and all(isinstance(x, str) and x for x in v)
    return Value(p.key, tuple(v) if ok else (), src, "override" if src.startswith("override") else "imported",
                 _iso(r.personal.mtime) if src == "imported" else None)


def _v_backends(r: "Reader", p, default) -> Value:
    v, src, problem = _json_or_profile(r, p, "backends")
    if problem:
        return Value(p.key, (), src, "override", None, problem)
    if v is None:
        return Value(p.key, default, "default")
    if not isinstance(v, list):
        return Value(p.key, (), src, None, None, "backends is not a list")
    names = []
    for item in v:
        n = str(item).strip().lower()
        if n and n != "claude" and n not in names and n in p.choices:
            names.append(n)
    return Value(p.key, tuple(names), src, "override" if src.startswith("override") else "imported",
                 _iso(r.personal.mtime) if src == "imported" else None)


def _v_hosts(r: "Reader", p, default) -> Value:
    v, src, problem = _json_or_profile(r, p, "hosts")
    if problem:
        return Value(p.key, (), src, "override", None, problem)
    if v is None:
        return Value(p.key, default, "default")
    return Value(p.key, tuple(v) if isinstance(v, list) else (), src,
                 "override" if src.startswith("override") else "imported",
                 _iso(r.personal.mtime) if src == "imported" else None,
                 None if isinstance(v, list) else "hosts is not a list")


def _v_beluga_home(r: "Reader", p, default) -> Value:
    """backends.beluga_home(): the dispatch environment name, else the profile's [dispatch] beluga_home, else
    BELUGA_HOME, else ~/.beluga. The first source that is set at all wins, as given: one holding only spaces
    still shadows the ones after it, and the answer is then the default."""
    def val(raw, source, by, at=None):
        s = raw.strip()
        return Value(p.key, s, source, by, at) if s else Value(p.key, default, "default")
    raw = r.env.get("GNOMONKIT_DISPATCH_BELUGA_HOME") or ""
    if raw:
        return val(raw, "override:GNOMONKIT_DISPATCH_BELUGA_HOME", "override")
    prof = str(r._profile_dispatch().get("beluga_home") or "")
    if prof:
        return val(prof, "imported", "imported", _iso(r.personal.mtime))
    raw = r.env.get("BELUGA_HOME") or ""
    if raw:
        return val(raw, "override:BELUGA_HOME", "override")
    return Value(p.key, default, "default")


_OFF_WORDS = ("off", "0", "false", "no")
_BLOCK_KEY = {}      # block id by catalogue key, filled when gk_blocks can be imported


def _blocks():
    try:
        import gk_blocks as B
        return B
    except Exception:  # noqa: BLE001
        return None


def _v_block(r: "Reader", p, default) -> Value:
    """gk_blocks.level(): an environment variable that says off wins, then the profile's [blocks] value as one
    of the block's levels, else the block's default. The turn-end nudge is also off when dispatch's own
    `turn_end_nudge` setting is false (the hook checks both)."""
    B = _blocks()
    block = None
    if B is not None:
        block = next((b for b in B.BLOCKS if b.get("key") == p.key), None)
    if block is None or len(block["levels"]) < 2:
        return r._generic(p, default)
    for var, off in block["env"]:
        raw = (r.env.get(var) or "").strip().lower()
        if raw and (raw in B.OFF_WORDS if off == "*" else raw == off):
            return Value(p.key, "off", "override:" + var, "override")
    table, _, name = block["key"].partition(".")
    pd = r._profile_data(tolerant=True)          # gk_blocks reads the profile with a byte-order mark allowed
    t = pd.get(table)
    if isinstance(t, dict) and name in t:
        lv = B._norm(block, t.get(name))
        if lv:
            return Value(p.key, lv, "imported", "imported", _iso(r.personal.mtime))
    if p.key == "blocks.turn_end_nudge":
        old = r._profile_dispatch().get("turn_end_nudge")
        env_old = (r.env.get("GNOMONKIT_DISPATCH_TURN_END_NUDGE") or "").strip().lower()
        if old is False:
            return Value(p.key, "off", "imported", "imported", _iso(r.personal.mtime))
        if env_old in _FALSE:
            return Value(p.key, "off", "override:GNOMONKIT_DISPATCH_TURN_END_NUDGE", "override")
    return Value(p.key, block["default"], "default")


def _v_memory_feature(r: "Reader", p, default) -> Value:
    """_common.memory_feature(): the environment variable (on or off words), then the profile's on or off, else
    auto (what auto comes to depends on whether a memory backend is set up, which is not read here)."""
    var = {"memory.history": "GNOMONKIT_HISTORY", "memory.lessons": "GNOMONKIT_LESSONS"}[p.key]
    raw = (r.env.get(var) or "").strip().lower()
    if raw in _TRUE or raw in _FALSE:
        return Value(p.key, "on" if raw in _TRUE else "off", "override:" + var, "override")
    f = r._profile_data()
    t = f.get("memory") if isinstance(f, dict) else None
    v = t.get(p.name) if isinstance(t, dict) else None
    if v in ("on", "off"):
        return Value(p.key, v, "imported", "imported", _iso(r.personal.mtime))
    return Value(p.key, default, "default")


def _v_auto_handoff(r: "Reader", p, default) -> Value:
    """context_watch.auto_handoff(): GNOMONKIT_AUTO_HANDOFF wins (anything but a no word is on), else the
    profile's bool, else on."""
    raw = (r.env.get("GNOMONKIT_AUTO_HANDOFF") or "").strip().lower()
    if raw:
        return Value(p.key, raw not in ("0", "off", "false", "no", "none"), "override:GNOMONKIT_AUTO_HANDOFF", "override")
    f = r._profile_data()
    t = f.get("context") if isinstance(f, dict) else None
    v = t.get("auto_handoff") if isinstance(t, dict) else None
    if isinstance(v, bool):
        return Value(p.key, v, "imported", "imported", _iso(r.personal.mtime))
    return Value(p.key, default, "default")


# the environment switch of each feature: (strip the value first, the words that mean off). Each hook or command
# reads its own, so the words and the stripping differ; a value that is set but is none of them means on.
_FEATURE_OFF = {
    "features.carryover": (True, ("off", "0", "false", "no")),
    "features.freshness": (False, ("0", "off", "false", "no")),
    "features.release_gap": (False, ("off",)),
    "features.trust_auto": (True, ("0", "off", "false", "no")),
    "features.page_nudge": (True, ("0", "off", "false", "no")),
    "features.browser_nudge": (True, ("0", "off", "false", "no")),
    "features.session_names": (True, ("0", "false", "off", "no")),
    "features.owner_queue": (True, ("off", "0", "false", "no")),
    "features.mcp_autostart": (True, ("0", "off", "no", "false")),
}


def _v_feature(r: "Reader", p, default) -> Value:
    """A feature switch: environment names only, each read the way its own hook reads it (see _FEATURE_OFF).
    The onboarding offer is the inverted one: any value in GNOMONKIT_NO_ONBOARDING, as given, turns it off."""
    if p.key == "features.onboarding_offer":
        for name in p.env_inverted:
            if r.env.get(name):
                return Value(p.key, False, "override:" + name, "override")
        return Value(p.key, default, "default")
    strip, offs = _FEATURE_OFF[p.key]
    for name in p.env:
        raw = r.env.get(name) or ""
        if raw:
            w = raw.strip().lower() if strip else raw.lower()
            return Value(p.key, w not in offs, "override:" + name, "override")
    return Value(p.key, default, "default")


def _v_projects_root(r: "Reader", p, default) -> Value:
    """gk_grants.default_root(): GNOMONKIT_PROJECTS_ROOT, then the plugin option, then the profile's projects.root,
    the first that is an existing folder and not a drive root or the home folder (the guard's own check). This
    is the value the grants guard uses; cleanup, reconcile and dispatch read the option first (root_divergence)."""
    try:
        import gk_grants as G
    except Exception:  # noqa: BLE001 - without the guard's module, the plain reading, said to be unchecked
        v = r._generic(p, default)
        return Value(v.key, v.value, v.source, v.set_by, v.set_at,
                     problem="gk_grants could not be loaded, so this root was not checked the way the guard checks it")
    for name in ("GNOMONKIT_PROJECTS_ROOT", "CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT"):
        ok = G.root_ok(r.env.get(name))
        if ok:
            return Value(p.key, ok, "override:" + name, "override")
    raw, f, found = r._stored(p)
    ok = G.root_ok(raw) if found and isinstance(raw, str) else None
    if ok:
        return Value(p.key, ok, "imported", "imported", _iso(f.mtime))
    return Value(p.key, default, "default", problem=f.problem if f is not None else None)


def _same_folder(a: str, b: str) -> bool:
    try:
        n = lambda x: os.path.normcase(os.path.realpath(os.path.expanduser(x)))  # noqa: E731
        return n(a) == n(b)
    except (OSError, ValueError):
        return a == b


def root_divergence(r: "Reader") -> str | None:
    """A sentence when cleanup, reconcile and dispatch (which take the plugin option first, as given) would not use
    the folder the grants guard uses (the environment name first, skipping a value that is not a usable folder);
    None when they agree or no override is set."""
    opt = r.env.get("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT") or ""
    env = r.env.get("GNOMONKIT_PROJECTS_ROOT") or ""
    if not opt and not env:
        return None
    other = (opt or env).strip()               # the option wins even when it is only spaces: they then use no folder
    guard = r.get("projects.root").value or ""
    if (guard and other and _same_folder(other, guard)) or (not guard and not other):
        return None
    return ("the grants guard uses %s, but cleanup, reconcile and dispatch read %s first and use %s; make the two "
            "names agree" % (guard or "no projects root", "the plugin option" if opt else "GNOMONKIT_PROJECTS_ROOT",
                             other or "no folder (it is blank)"))


_SPECIAL = {
    "dispatch.max_sessions": _v_max_sessions,
    "autonomy.limit_orders": _v_limit_orders,
    "dispatch.alert_command": _v_alert_command,
    "dispatch.backends": _v_backends,
    "dispatch.hosts": _v_hosts,
    "dispatch.beluga_home": _v_beluga_home,
    "memory.history": _v_memory_feature,
    "memory.lessons": _v_memory_feature,
    "context.auto_handoff": _v_auto_handoff,
    "projects.root": _v_projects_root,
    "features.onboarding_offer": _v_feature,
}
for _k in _FEATURE_OFF:
    _SPECIAL[_k] = _v_feature
for _k in ("interlock", "heredoc", "history_check", "reply_check", "turn_end_nudge", "worktree_guard",
           "retired_forward"):
    _SPECIAL["blocks." + _k] = _v_block


# ---- the reader ----------------------------------------------------------------------------------------------
class Reader:
    """Reads every source once and answers for any key. Never raises."""

    def __init__(self, home=None, env=None, profile=None, restricted=None):
        """`restricted`: whether the caller is an agent (or a process nobody started), which the session cap
        treats differently from a person at a terminal; None finds out the way dispatch does."""
        self.restricted = restricted
        self.env = os.environ if env is None else env
        self.home = home or gnomonkit_home(self.env)
        if profile:
            self.profile_path, self.profile_why = os.path.expanduser(profile), "given"
        else:
            self.profile_path, self.profile_why = profile_path(self.env, self.home)
        self.personal = _File(self.profile_path)
        self.machine = _File(os.path.join(self.home, "machine.toml"))
        self.plan_status = _File(PS.path(self.home, self.env), "json")
        # the old hand-kept subscription file: read only until the plan status file exists (it is imported once)
        self.subscription = _File(PS.old_subscription_path(self.home, self.env), "json")
        self._plan = None
        self.orders = _File(os.path.join(self.home, "usage-orders.json"), "json")
        self.looser: list = []           # looser overrides in use, one line each (ignored once the readers move)
        self.value_problems: list = []   # stored or override values that do not fit, one line each

    # -- the plan status file (gk_planstatus): what the user set, the old subscription file imported once ----------
    def _plan_user(self) -> dict:
        """The user block of the plan status file, as gk_planstatus.read() gives it (the old subscription file's entry
        in effect this month until the status file is first written)."""
        if self._plan is None:
            try:
                self._plan = PS.read(self.home, self.env).get("user") or {}
            except Exception:  # noqa: BLE001 - never raises
                self._plan = {}
        return self._plan

    # -- per-source lookups ------------------------------------------------------------------------------
    def _stored(self, p):
        """(raw, file, found) from the file this key is stored in today."""
        if p.scope == "machine":
            f = self.machine
            if isinstance(f.data, dict) and p.name in f.data:
                return f.data[p.name], f, True
            return None, f, False
        if p.store == "plan":
            f = self.plan_status if self.plan_status.exists else self.subscription
            field = {"label": "name", "api_credit_usd": "credit_usd"}.get(p.name, p.name)
            raw = self._plan_user().get(field)
            if raw is not None:
                return raw, f, True
            return None, f, False
        if p.table == "features":
            return None, None, False               # environment names only, for now
        f = self.personal
        if f.bom and p.key not in BOM_TOLERANT and p.table != "blocks":
            return None, f, False                  # most readers open the profile as plain utf-8: a mark makes it unreadable to them
        if isinstance(f.data, dict):
            raw, found = _lookup(f.data, PROFILE_NAME.get(p.key, p.key))
            if found and p.key in STRING_ONLY and not isinstance(raw, str):
                return None, f, False              # the dispatch reader takes this one as text only, so a list is not read
            if found:
                return raw, f, True
            # the fold: dispatch.turn_end_nudge = false is blocks.turn_end_nudge = off
            for old, new in FOLDED.items():
                if new == p.key:
                    raw, found = _lookup(f.data, old)
                    if found and raw is False:
                        return "off", f, True
        return None, f, False

    def _override(self, p):
        """(value, name) of the first plugin option or environment name that is set and fits; else (None, None)."""
        for name in p.overrides:
            raw = (self.env.get(name) or "").strip()
            if raw:
                v, problem = normalise(p, raw, from_text=True)
                if problem:
                    # the value itself is never echoed: it may be a credential
                    self.value_problems.append("%s: %s is set to a value that is %s; ignored" % (p.key, name, problem))
                    continue
                return v, name
        for name in p.env_inverted:
            raw = (self.env.get(name) or "").strip().lower()
            if raw in _TRUE:
                return False, name
        return None, None

    # -- the answer --------------------------------------------------------------------------------------------
    def get(self, key: str) -> Value:
        try:
            return self._get(key)
        except Exception as e:  # noqa: BLE001 - a reader that raises is worse than a default
            p = K.BY_KEY.get(key)
            return Value(key, p.default if p else None, "default" if p else "unknown",
                         problem="could not read: %s" % type(e).__name__)

    def _get(self, key: str) -> Value:
        p = K.BY_KEY.get(key)
        if p is None:
            return Value(key, None, "unknown", problem="not a preference")
        default = p.default if not isinstance(p.default, list) else tuple(p.default)
        special = _SPECIAL.get(key)
        if special is not None:
            v = special(self, p, default)
        else:
            v = self._generic(p, default)
        self._note_looser(p, v, default)
        return v

    def _generic(self, p, default) -> Value:
        """override (plugin option, then environment name) > profile > default: the order most components use."""
        raw, f, found = self._stored(p)
        stored, set_at, problem = None, None, None
        if found:
            stored, problem = normalise(p, raw)
            if problem:
                problem = "%s in %s is %s; the default applies" % (p.key, f.path, problem)
                self.value_problems.append(problem)
                found = False
            else:
                set_at = _iso(f.mtime)
        elif f is not None and f.problem:
            problem = f.problem
        ov, ov_name = self._override(p)
        if ov_name is not None:
            return Value(p.key, ov, "override:" + ov_name, "override", None, problem)
        if found:
            return Value(p.key, stored, "imported", "imported", set_at, problem)
        if problem and p.tier == "user" and _strictest(p) is not None:
            # a file that cannot be read must not switch a guard off
            return Value(p.key, _strictest(p), "default", problem=problem)
        return Value(p.key, default, "default", problem=problem)

    def _note_looser(self, p, v, default) -> None:
        """A user-tier override in use that is looser than the stored value (or the default): a later part
        ignores it, today it counts. Recorded beside the value, never instead of it."""
        if p.tier != "user" or not v.source.startswith("override:"):
            return
        stored = None
        try:
            raw, _f, found = self._stored(p)
            if found:
                stored, problem = normalise(p, raw)
                if problem:
                    stored = None
        except Exception:  # noqa: BLE001
            stored = None
        base = stored if stored is not None else default
        if not _as_strict_or_looser(p, v.value, base):
            v.looser = "%s is looser than %s; it is in use today and will be ignored once the readers move" % (
                v.source.split(":", 1)[1], display_text(p.key, base))
            self.looser.append("%s: %s" % (p.key, v.looser))

    # -- keys whose component reads them in its own way ---------------------------------------------------------
    def _profile_data(self, tolerant: bool = False) -> dict:
        """The personal profile's tables as the real reader sees them: {} for a file that starts with a byte-order
        mark unless the reader allows one (tolerant)."""
        d = self.personal.data
        if not isinstance(d, dict) or (self.personal.bom and not tolerant):
            return {}
        return d

    def _profile_dispatch(self) -> dict:
        d = self._profile_data().get("dispatch")
        return d if isinstance(d, dict) else {}

    def _is_restricted(self) -> bool:
        """dispatch.restricted_caller(): an agent, or a process no person and no agent started."""
        if self.restricted is not None:
            return bool(self.restricted)
        try:
            import gk_grants
            c = gk_grants.who()
            return c.get("via") == "agent" or bool(c.get("anonymous"))
        except Exception:  # noqa: BLE001 - when the caller cannot be told, the stricter reading
            return True

    def _claude_settings(self) -> dict:
        d = (self.env.get("CLAUDE_CONFIG_DIR") or "").strip()
        base = os.path.expanduser(d) if d else os.path.join(os.path.expanduser("~"), ".claude")
        try:
            with open(os.path.join(base, "settings.json"), encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            return {}
        return cfg if isinstance(cfg, dict) else {}




    def snapshot(self) -> list:
        return [self.get(p.key) for p in K.PREFS]

    def explain(self, key: str) -> str:
        v = self.get(key)
        p = K.BY_KEY.get(key)
        if p is None:
            return "%s is not a preference Gnomonkit knows." % key
        where = "Preferences, %s" % K.GROUP_TITLES[p.group].split(":")[0]
        div = (" Note: " + root_divergence(self) + ".") if key == "projects.root" and root_divergence(self) else ""
        if not v.decided:
            return ("You have not decided this; the default is %s. Change it on the board (%s) or tell me.%s"
                    % (display_text(key, v.value), where, div))
        if v.source.startswith("override:"):
            return "%s is %s, set by %s.%s" % (p.ask.rstrip("?"), display_text(key, v.value),
                                              v.source.split(":", 1)[1], div)
        when = (" on %s" % v.set_at[:10]) if v.set_at else ""
        return "You set this to %s%s (from your existing settings).%s" % (display_text(key, v.value), when, div)

    # -- check -----------------------------------------------------------------------------------------------
    def unknown_keys(self) -> list:
        """Dotted keys in the personal profile and the machine profile that no preference, fold or known
        omission accounts for."""
        known = {PROFILE_NAME.get(p.key, p.key) for p in K.PREFS if p.scope == "personal" and p.store == "personal"
                 and p.table != "features"}
        known |= set(FOLDED) | set(LEFT_OUT)
        out = []

        def walk(d, prefix):
            for k, v in d.items():
                dotted = prefix + k
                if dotted in known:
                    continue
                if isinstance(v, dict):
                    walk(v, dotted + ".")
                else:
                    out.append(dotted)

        if isinstance(self.personal.data, dict):
            walk(self.personal.data, "")
        if isinstance(self.machine.data, dict):
            mk = {p.name for p in K.PREFS if p.scope == "machine"} | {"label"}
            out += ["machine.toml: " + k for k in self.machine.data if k not in mk]
        return sorted(out)

    def check(self) -> dict:
        """{"ok", "problems", "unknown", "looser", "files"}: everything wrong with the settings, never raising."""
        try:
            self.looser, self.value_problems = [], []
            self.snapshot()
            problems = []
            old_sub = () if self.plan_status.exists else (self.subscription,)
            for f in (self.personal, self.machine, self.plan_status, *old_sub, self.orders):
                if f.problem:
                    problems.append(f.problem)
            if self.personal.bom:
                problems.append("%s starts with a byte-order mark; most readers open it as plain utf-8 and ignore it "
                                "(save it as UTF-8 without a mark)" % self.profile_path)
            if old_sub and self.subscription.bom:
                problems.append("%s starts with a byte-order mark; the plan loader reads plain utf-8 and finds no plan "
                                "(save it as UTF-8 without a mark)" % self.subscription.path)
            problems += self.value_problems
            cat = K.problems()
            problems += ["catalogue: " + c for c in cat]
            unknown = self.unknown_keys()
            div = root_divergence(self)
            divergent = ["projects.root: " + div] if div else []
            return {"ok": not (problems or unknown or self.looser or divergent), "problems": sorted(set(problems)),
                    "unknown": unknown, "looser": sorted(set(self.looser)), "divergent": divergent,
                    "files": {"personal": self.profile_path, "personal_from": self.profile_why,
                              "personal_exists": self.personal.exists, "machine": self.machine.path,
                              "machine_exists": self.machine.exists}}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "problems": ["check failed: %s" % type(e).__name__], "unknown": [], "looser": [], "files": {}}

    # -- the dry run of the migration ------------------------------------------------------------------------
    def migrate_report(self) -> dict:
        """What the first migration would import, and what it would report. Writes nothing."""
        try:
            self.looser, self.value_problems = [], []
            imports, looser = [], []
            for p in K.PREFS:
                raw, f, found = self._stored(p)
                if not found:
                    continue
                value, problem = normalise(p, raw)
                if problem:
                    continue
                src = PROFILE_NAME.get(p.key, p.key) if f is self.personal else os.path.basename(f.path)
                if f is self.personal and not _lookup(f.data, src)[1]:
                    src = next((old for old, new in FOLDED.items() if new == p.key), src)
                row = {"key": p.key, "value": display_value(p.key, value), "from": src, "file": f.path, "set_at": _iso(f.mtime),
                       "differs_from_default": value != (p.default if not isinstance(p.default, list) else tuple(p.default)),
                       "folded": PROFILE_NAME.get(p.key) is not None or (src != p.key and f is self.personal),
                       "tier": p.tier}
                imports.append(row)
                if p.tier == "user" and not _as_strict_or_looser(p, value, p.default):
                    looser.append(p.key)
            ov = self.get("autonomy.limit_orders")        # a state file, not a profile key
            if ov.source == "imported":
                imports.append({"key": ov.key, "value": ov.value, "from": "usage-orders.json",
                                "file": os.path.join(self.home, "usage-orders.json"), "set_at": ov.set_at,
                                "differs_from_default": ov.value is not True, "folded": False, "tier": "user"})
            folded = [r["from"] + " -> " + r["key"] for r in imports if r["folded"]]
            left_out = []
            if isinstance(self.personal.data, dict):
                for old, why in LEFT_OUT.items():
                    if _lookup(self.personal.data, old)[1]:
                        left_out.append({"key": old, "why": why})
            return {"writes": 0, "source": self.profile_path, "source_exists": self.personal.exists,
                    "import": imports, "folded": folded, "looser_user_values": looser, "left_out": left_out,
                    "unknown": self.unknown_keys(),
                    "problems": sorted({f.problem for f in (self.personal, self.machine) if f.problem} | set(self.value_problems))}
        except Exception as e:  # noqa: BLE001
            return {"writes": 0, "import": [], "folded": [], "looser_user_values": [], "left_out": [], "unknown": [],
                    "problems": ["migration report failed: %s" % type(e).__name__]}


# ---- module-level shortcuts ---------------------------------------------------------------------------------
def get(key: str, home=None, env=None, profile=None) -> Value:
    return Reader(home, env, profile).get(key)


def explain(key: str, home=None, env=None, profile=None) -> str:
    return Reader(home, env, profile).explain(key)


def check(home=None, env=None, profile=None) -> dict:
    return Reader(home, env, profile).check()


def migrate_report(home=None, env=None, profile=None) -> dict:
    return Reader(home, env, profile).migrate_report()
