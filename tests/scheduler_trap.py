"""The trap behind tests/conftest.py's `_no_real_scheduler` (#815): which commands change a real scheduler."""
from __future__ import annotations

import base64
import os

WORDS = ("register-scheduledtask", "unregister-scheduledtask", "set-scheduledtask", "new-scheduledtask",
         "schtasks /create", "schtasks /delete", "schtasks /change")
CHANGING = ("enable", "disable", "bootstrap", "bootout", "load", "unload")


def scheduler_change(cmd) -> str:
    """Why `cmd` (a Popen argument) would register, change or remove a scheduled task, systemd unit, launchd
    agent or cron entry, or an empty string. A PowerShell -EncodedCommand is read too."""
    words = [str(a) for a in (cmd if isinstance(cmd, (list, tuple)) else [cmd])]
    low = [w.lower() for w in words]
    if not low:
        return ""
    exe = os.path.basename(low[0].replace("\\", "/"))
    exe = exe[:-4] if exe.endswith(".exe") else exe
    text = " ".join(low)
    for i, w in enumerate(low):
        if w in ("-encodedcommand", "-e", "-enc") and i + 1 < len(words):
            try:
                text += " " + base64.b64decode(words[i + 1]).decode("utf-16-le", "replace").lower()
            except (ValueError, TypeError):
                pass
    if exe == "schtasks" and any(v in low for v in ("/create", "/delete", "/change")):
        return "schtasks " + " ".join(low[1:3])
    if exe in ("systemctl", "launchctl") and any(v in low for v in CHANGING):
        return exe + " " + " ".join(low[1:4])
    if exe == "crontab" and "-l" not in low:
        return "crontab"
    for w in WORDS:
        if w in text:
            return w
    return ""
