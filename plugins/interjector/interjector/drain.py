"""`dispatch.py drain`: the owner page's answer drain as one command, with the model step kept out of the primary.

The owner page's answers live in the published page's own store, which only a Claude session's Artifact tools can
read or write. The rest of the drain is a script: a relay program (dispatch.drain_relay) keeps the app's answers
and the page's imported items, and speaks this contract (all JSON on stdout):

    <relay> tick --html PAGE --version V   {"write_db": [{"doc_id", "data"}...], "dashboard_unread": [ids],
                                            "action_needed": [sentences], ...}   exit 0 clean, 3 behind
    <relay> mark-synced ID...              after the rows were written
    <relay> merge-db FILE                  the page store's answer documents, read with db_list
    <relay> ack ID --by NAME [--acted]     a session was handed the answer

One drain run:

1. the relay's tick re-imports the saved page and prints the rows to write;
2. ONE small-model run (dispatch.routine_model on dispatch.routine_host, never the primary) with only the
   Artifact data tools allowed writes the rows (db_get first: a document the owner answered on the page since is
   left alone), lists the store's answers, and prints them as JSON;
3. the script marks the rows synced, merges the documents into the relay, and routes every page answer no session
   has had to the session that owns the item, word for word (interjector/ownerpage.py), acks it, and takes the
   answered section off the saved page;
4. when the page changed, a second model run republishes it (publish_files with the saved HTML);
5. what is left of the relay's action list (an app answer no session could take, a filed owner step the page does
   not show, a Done answer to check) is returned as findings: those need a judgement.

Everything that runs a program is injected, so the tests use a stub relay and a stub model.
"""
from __future__ import annotations

import json
import re
import time

ART = "mcp__claude-artifacts__"
DATA_TOOLS = (ART + "db_get", ART + "db_write", ART + "db_list")
PUBLISH_TOOLS = (ART + "get_artifact", ART + "list_files", ART + "publish_files")
KEY = "drain:"

WRITE_PROMPT = """You are a one-step data runner with no other task. Use only the Artifact data tools.
The artifact is {artifact}. Its collection is `answers`.

1. For each row below: db_get answers/<doc_id>. If the document exists and its `at` is later than the row's
   `at`, skip the row. Otherwise db_write op set, path answers/<doc_id>, the row's data exactly, with ifVersion
   from the db_get when the document exists.
2. Then db_list the `answers` collection.
3. Reply with ONE JSON object and nothing else:
   {{"written": [doc ids written], "skipped": [doc ids skipped], "docs": [every listed document as {{"id": ..., "data": {{...}}}}], "errors": [short texts]}}

Rows (JSON):
{rows}
"""

PUBLISH_PROMPT = """You are a one-step publisher with no other task. Republish the artifact {artifact} from the
file {path} (served as index.html): read its live version with get_artifact, then publish_files with that
version as base_version and shared_live set to the read value it returns when that value is users, org or public.
Change nothing else. Reply with ONE JSON object and nothing else: {{"published": "<new version id or null>", "error": "<short text or empty>"}}
"""


def last_json(text: str):
    """The last top-level JSON object in a model's reply (it may wrap it in prose or a code fence)."""
    s = str(text or "")
    for m in reversed(list(re.finditer(r"\{", s))):
        try:
            v = json.loads(s[m.start():s.rfind("}") + 1])
            if isinstance(v, dict):
                return v
        except ValueError:
            continue
    return None


def model_argv(model: str, tools) -> list:
    """The headless Claude run for one model step: no session saved, only the given tools allowed."""
    return ["-p", "--model", model or "haiku", "--output-format", "text", "--no-session-persistence",
            "--allowedTools", ",".join(tools)]


class Drain:
    """relay(argv) -> (rc, stdout); model(prompt, tools) -> reply text or raises; deliver(item, text) -> session
    name or None (None: nobody took it); page: interjector.ownerpage functions bound to the saved page's path."""

    def __init__(self, relay, model, deliver, page_path, artifact: str, clock=time.time, items_base=None):
        self.relay, self.model, self.deliver = relay, model, deliver
        self.page_path, self.artifact, self.clock = page_path, artifact, clock
        self.items_base = items_base        # the projects' item files (pagedata.items_dir); None: the default

    def _tick(self, with_html: bool) -> dict:
        argv = ["tick"]
        if with_html and self.page_path.is_file():
            argv += ["--html", str(self.page_path), "--version", time.strftime("%Y-%m-%d %H:%M",
                                                                                time.localtime(self.clock()))]
        rc, out = self.relay(argv)
        d = last_json(out)
        if rc not in (0, 3) or not isinstance(d, dict) or not d.get("ok", True):
            raise RuntimeError(f"the relay's tick failed (exit {rc})")
        return d

    def run(self, dry_run: bool = False) -> dict:
        from interjector import ownerpage as OP
        from interjector import pagedata as PD
        res = {"written": 0, "skipped": 0, "merged": 0, "routed": [], "removed": [], "published": None,
               "left": [], "errors": [], "model_runs": 0}
        tick = self._tick(True)
        rows = [r for r in tick.get("write_db") or [] if isinstance(r, dict) and r.get("doc_id")]
        if dry_run:
            res.update(would_write=len(rows), unread=list(tick.get("dashboard_unread") or []),
                       left=list(tick.get("action_needed") or []))
            return res
        if not self.artifact:
            res["errors"].append("dispatch.owner_page_artifact is not set: the page's store cannot be read")
            res["left"] = list(tick.get("action_needed") or [])
            return res
        reply = last_json(self.model(WRITE_PROMPT.format(artifact=self.artifact, rows=json.dumps(rows, ensure_ascii=False)),
                                     DATA_TOOLS))
        res["model_runs"] += 1
        if not isinstance(reply, dict):
            res["errors"].append("the model step gave no usable reply; nothing was marked synced")
            res["left"] = list(tick.get("action_needed") or [])
            return res
        done = [str(x) for x in (reply.get("written") or []) + (reply.get("skipped") or [])]
        res["written"], res["skipped"] = len(reply.get("written") or []), len(reply.get("skipped") or [])
        res["errors"] += [str(e)[:200] for e in reply.get("errors") or []]
        if done:
            self.relay(["mark-synced", *done])
        docs = [d for d in reply.get("docs") or [] if isinstance(d, dict)]
        if docs:
            import tempfile
            import os
            fd, tmp = tempfile.mkstemp(suffix=".json", prefix="drain-docs-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(docs, f, ensure_ascii=False)
            try:
                rc, out = self.relay(["merge-db", tmp])
                res["merged"] = int((last_json(out) or {}).get("merged") or 0) if rc == 0 else 0
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        # route the page's answers no session has had, then take their sections off the page
        after = self._tick(False)
        by_id = {}
        for d in docs:
            data = d.get("data") if isinstance(d.get("data"), dict) else d
            sid = str(d.get("id") or data.get("section") or "")
            if sid:
                by_id[sid] = data
        try:
            page = self.page_path.read_text(encoding="utf-8")
        except OSError:
            page = ""
        items = {i["id"]: i for i in OP.items(page)}
        data_page = PD.has_data(self.page_path, self.items_base)
        if data_page:
            # the page is made from the projects' item files: the item's own project decides who gets the answer
            PD.save_answers_seen(self.page_path, PD.answers_from_docs(docs))
            items.update(PD.routing_items(PD.load_all(self.items_base)))
        answered, outcomes = [], []
        for sid in after.get("dashboard_unread") or []:
            data = by_id.get(str(sid)) or {}
            item = items.get(str(sid)) or {"id": str(sid), "title": data.get("title") or "", "ref": "", "project": ""}
            verdict = str(data.get("verdict") or "")
            if not verdict:
                continue
            who = self.deliver(item, OP.answer_text(item, verdict, str(data.get("note") or "")))
            outcomes.append((str(sid), verdict, str(data.get("note") or ""), str(data.get("at") or ""), who or ""))
            if not who:
                res["left"].append(f"page answer {sid} has no session to take it")
                continue
            self.relay(["ack", str(sid), "--by", who])
            res["routed"].append({"id": str(sid), "to": who})
            answered.append(str(sid))
        if data_page:
            # recorded on the items, so the dashboard shows them answered; the published page still loses them
            got = PD.apply_answers(outcomes, self.items_base, self.clock(), via="page")
            res["recorded"] = got["routed"] + got["held"]       # only what an item file actually took
            res["left"] += [f"page answer {s} was not recorded on its item (no open item, or its file is busy or "
                            "unreadable)" for s in got["missing"]]
        if answered:
            res["removed"] = OP.remove_from_file(self.page_path, answered)
        res["left"] += [t for t in after.get("action_needed") or []
                        if not str(t).startswith(("write_db", "pass on these dashboard answers", "pull the dashboard"))]
        if res["removed"]:
            res["published"] = self.publish()
            res["model_runs"] += 1
        return res

    def publish(self):
        """Republish the saved page (one model run); the new version, or None."""
        reply = last_json(self.model(PUBLISH_PROMPT.format(artifact=self.artifact, path=str(self.page_path)),
                                     PUBLISH_TOOLS))
        return (reply or {}).get("published") or None


def findings(res: dict, day: str) -> list:
    """(key, line) for the poll: the errors and what is left of the relay's list, once a day each."""
    import hashlib
    out = []
    for t in list(res.get("errors") or []) + list(res.get("left") or []):
        h = hashlib.sha1(re.sub(r"\d+", "#", str(t)).encode("utf-8")).hexdigest()[:10]
        out.append((f"{KEY}{h}:{day}", f"owner page drain: {str(t)[:300]}"))
    return out


def summary(res: dict) -> str:
    bits = [f"{res.get('written', 0)} written", f"{res.get('skipped', 0)} skipped", f"{res.get('merged', 0)} merged",
            f"{len(res.get('routed') or [])} routed", f"{len(res.get('removed') or [])} taken off the page",
            f"{res.get('model_runs', 0)} model run(s)"]
    s = "drain: " + ", ".join(bits)
    if res.get("published"):
        s += f"; page republished ({res['published']})"
    for r in res.get("routed") or []:
        s += f"\n  {r['id']} -> {r['to']}"
    for t in res.get("errors") or []:
        s += f"\n  error: {t}"
    for t in res.get("left") or []:
        s += f"\n  needs a judgement: {t}"
    return s
