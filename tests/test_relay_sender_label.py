"""A note relayed with `python -m interjector say` is labelled for who sent it (synthetic ids only)."""
import argparse
import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))

import ij_store as S  # noqa: E402
import gk_grants as GR  # noqa: E402

TARGET = "tgt" + "0" * 8 + "-aaaa"
SENDER = "snd" + "1" * 5 + "-bbbb-cccc"


def _run(monkeypatch, tmp_path, in_code: bool):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SENDER)
    M = importlib.import_module("interjector.__main__")
    from interjector import relay
    monkeypatch.setattr(M, "_resolve", lambda s: TARGET)
    monkeypatch.setattr(M, "_successor", lambda s: (s, None))
    monkeypatch.setattr(GR, "in_claude_code", lambda: in_code)
    monkeypatch.setattr(relay, "refusal", lambda sid, entries=None, once=True: None)
    args = argparse.Namespace(session=TARGET, text="please merge it", match=None)
    assert M._write(args, "comment") == 0
    notes = [json.loads(p.read_text(encoding="utf-8")) for p in (S.session_dir(TARGET) / "inbox").glob("*.json")]
    assert len(notes) == 1
    return notes[0]


def test_note_from_another_session_is_labelled_with_the_sender(monkeypatch, tmp_path):
    note = _run(monkeypatch, tmp_path, in_code=True)
    assert note["source"] == "session:" + SENDER[:8]
    label = S.label(note)
    assert "not the user" in label and SENDER[:8] in label and "from the user" not in label


def test_note_typed_at_a_terminal_is_the_users(monkeypatch, tmp_path):
    note = _run(monkeypatch, tmp_path, in_code=False)
    assert note["source"] == "user"
    assert S.label(note).startswith("INTERJECTOR (from the user")
