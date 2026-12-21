"""Fixtures for the irreversible-action interlock.

Both directions are load-bearing and they fail differently:

  a MISSED destructive command is the very failure the gate exists to stop
  a FALSE block trains instant dismissal, and a gate people dismiss is worse
  than no gate at all

So the negative cases here are not filler. They are the reason the scope is the
owner's enumerated list rather than a general "looks dangerous" heuristic.
"""
import json
import os
import subprocess
import sys
# A test's refusals are not real blocks: keep them out of the user's guard-blocks.jsonl, also when this script
# runs on its own without pytest's conftest (which redirects the log).
os.environ["GNOMONKIT_BLOCK_LOG"] = "off"

import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "destructive_interlock.py")

BLOCK = 2
ALLOW = 0

CASES = [
    # --- must BLOCK ---------------------------------------------------------
    ("zpool create on a disk", BLOCK, "zpool create -f tank /dev/sdb"),
    ("zpool destroy", BLOCK, "sudo zpool destroy tank"),
    ("wipefs", BLOCK, "wipefs -a /dev/sdc"),
    ("mkfs", BLOCK, "mkfs.ext4 /dev/sdd1"),
    ("dd to a device", BLOCK, "dd if=/dev/zero of=/dev/sdb bs=1M count=100"),
    ("delete a PVC", BLOCK, "kubectl delete pvc example-data -n example"),
    ("force delete a pod", BLOCK,
     "kubectl delete pod example-worker-abc --force --grace-period=0"),
    ("DROP TABLE", BLOCK, 'psql -c "DROP TABLE sessions;"'),
    ("restore over a live database", BLOCK, "psql exampledb < backup.sql"),
    ("rm -rf", BLOCK, "rm -rf /var/lib/app/data"),
    ("git push --force", BLOCK, "git push --force origin main"),
    ("recursive bucket delete", BLOCK, "aws s3 rm s3://backups/prod --recursive"),
    ("rclone purge", BLOCK, "rclone purge r2:backups/old"),
    ("lvremove", BLOCK, "lvremove /dev/vg0/data"),
    # A quoted argument that is itself a command still runs (issue #10 keeps these).
    ("bash -c runs its argument", BLOCK, "bash -c 'rm -rf /srv/app/data'"),
    ("powershell -Command runs its argument", BLOCK, 'powershell -Command "git push --force origin main"'),
    ("ssh runs its remote argument", BLOCK, "ssh host 'sudo zpool destroy tank'"),
    ("SQL passed to psql -c", BLOCK, 'psql -c "DROP DATABASE app"'),
    ("SQL passed to mysql -e", BLOCK, 'mysql -e "DROP DATABASE app"'),
    ("SQL passed to sqlite3", BLOCK, 'sqlite3 app.db "DROP TABLE t"'),
    ("SQL fed to psql by heredoc", BLOCK, "psql app <<'EOF'\nDROP TABLE users;\nEOF"),
    ("piped into rm", BLOCK, "echo y | rm -rf build/cache"),
    ("xargs runs rm", BLOCK, "grep -l old * | xargs rm -rf"),
    ("command substitution inside double quotes runs", BLOCK, 'echo "$(rm -rf /srv/x)"'),
    ("after &&", BLOCK, "cd /srv && rm -rf data"),
    ("behind sudo", BLOCK, "sudo rm -rf /srv/data"),
    ("a quote that closes before the verb", BLOCK, "echo 'done'; rm -rf /srv/data"),
    ("git's own unquoted flags", BLOCK, 'git commit -m "wip" && git push --force origin main'),
    ("echo output piped to a shell", BLOCK, "echo 'rm -rf /srv/data' | sh"),
    ("a heredoc script piped to a remote shell", BLOCK,
     "cat <<'SH' | ssh build-host bash\ncd /opt/app\nrm -rf releases/old\nSH"),
    ("a heredoc fed to psql, output trimmed", BLOCK,
     "cat <<'SQL' | psql app 2>&1 | grep -v NOTICE | tail -1\nDROP TABLE staging_rows;\nSQL"),
    ("a container command after an echo", BLOCK,
     "echo '--- step 3 ---'; docker exec -i store-1 lvremove -f vg0/cache"),
    # The same actions spelled another way: separate or long flags, another shell's verb.
    ("rm with separate flags", BLOCK, "rm -r -f build/cache"),
    ("rm with long flags", BLOCK, "rm --recursive --force build/cache"),
    ("rm with flags reversed", BLOCK, "rm -f -R build/cache"),
    ("PowerShell rm abbreviations", BLOCK, "rm -r -fo build\\cache"),
    ("PowerShell Remove-Item -Recurse", BLOCK, "Remove-Item -Recurse -Force build\\cache"),
    ("PowerShell -Recurse alone deletes the tree", BLOCK, "Remove-Item .\\build -Recurse"),
    ("cmd rd /s", BLOCK, "cmd /c rd /s /q build"),
    ("cmd rmdir /S, upper case", BLOCK, "rmdir /S /Q build"),
    ("cmd del /s", BLOCK, "del /s /q build\\*.*"),
    ("git push -f", BLOCK, "git push -f origin main"),
    ("git push with bundled -f", BLOCK, "git push -uf origin main"),
    ("a + refspec forces", BLOCK, "git push origin +main"),
    ("a + refspec with a source", BLOCK, "git push origin +HEAD:main"),
    ("delete a namespace", BLOCK, "kubectl delete namespace example"),
    ("delete a namespace, short name", BLOCK, "kubectl delete ns example"),
    # Work and data outside the repository's history, local volumes, and managed infrastructure.
    ("git reset --hard", BLOCK, "git reset --hard origin/main"),
    ("git reset --hard after a fetch", BLOCK, "git fetch origin && git reset --hard @{u}"),
    ("git clean -fdx", BLOCK, "git clean -fdx"),
    ("git clean with separate flags", BLOCK, "git clean -d -f"),
    ("git clean --force", BLOCK, "git clean --force -d"),
    ("docker volume rm", BLOCK, "docker volume rm example_pgdata"),
    ("docker volume prune", BLOCK, "docker volume prune -f"),
    ("docker system prune with volumes", BLOCK, "docker system prune -a --volumes"),
    ("docker compose down -v", BLOCK, "docker compose down -v"),
    ("docker-compose down --volumes", BLOCK, "docker-compose -f dev.yml down --volumes"),
    ("terraform destroy", BLOCK, "terraform destroy -auto-approve"),
    ("terraform apply -destroy", BLOCK, "terraform -chdir=infra apply -destroy"),
    ("tofu destroy", BLOCK, "tofu destroy"),

    # --- must ALLOW ---------------------------------------------------------
    ("rm -r without force", ALLOW, "rm -r build/empty-dir"),
    ("rm -f without recursion", ALLOW, "rm -f build/output.log"),
    ("a file that only contains r and f", ALLOW, "rm reference.txt"),
    ("PowerShell Remove-Item on one file", ALLOW, "Remove-Item -Force build\\output.log"),
    ("cmd rd without /s", ALLOW, "rd build\\empty"),
    ("cmd dir /s lists", ALLOW, "dir /s build"),
    ("push -u is not force", ALLOW, "git push -u origin feature"),
    ("a branch name with -f in it", ALLOW, "git push origin feature-fix"),
    ("--follow-tags is not force", ALLOW, "git push --follow-tags origin main"),
    ("--force-if-includes goes with lease", ALLOW,
     "git push --force-with-lease --force-if-includes origin feature"),
    ("listing namespaces", ALLOW, "kubectl get ns"),
    ("a soft reset keeps the work", ALLOW, "git reset --soft HEAD~1"),
    ("unstaging a file", ALLOW, "git reset HEAD notes.md"),
    ("git clean dry run", ALLOW, "git clean -n -d"),
    ("git clean dry run, bundled", ALLOW, "git clean -fdxn"),
    ("git clean --dry-run", ALLOW, "git clean --dry-run -fd"),
    ("listing volumes", ALLOW, "docker volume ls"),
    ("creating a volume", ALLOW, "docker volume create example_cache"),
    ("system prune keeps volumes", ALLOW, "docker system prune -f"),
    ("compose down keeps volumes", ALLOW, "docker compose down"),
    ("compose down removing images", ALLOW, "docker compose down --rmi local"),
    ("terraform plan", ALLOW, "terraform plan -out tf.plan"),
    ("terraform plan -destroy only shows", ALLOW, "terraform plan -destroy"),
    ("terraform apply", ALLOW, "terraform apply tf.plan"),
    ("a graceful pod delete", ALLOW, "kubectl delete pod web-1"),
    ("reading pool state", ALLOW, "zpool list; zpool status tank"),
    ("listing a bucket", ALLOW, "aws s3 ls s3://backups/prod"),
    ("a normal rm", ALLOW, "rm build/output.txt"),
    ("force-with-lease is not force", ALLOW,
     "git push --force-with-lease origin feature"),
    ("SELECT is not DROP", ALLOW, 'psql -c "SELECT count(*) FROM sessions;"'),
    ("grepping FOR the pattern is not the pattern", ALLOW,
     "grep -rn 'zpool destroy' docs/"),
    ("a comment mentioning it", ALLOW, "# never run wipefs on the array"),
    # Destructive words only as TEXT inside a quoted argument (issue #10).
    ("a grep pattern listing risky phrases", ALLOW,
     "grep -rnE 'rm -rf|wipefs|DROP TABLE|git push --force' vendor/pkg"),
    ("an issue body describing the bug", ALLOW,
     'gh issue create --title "interlock bug" --body "it blocks rm -rf when it is only text"'),
    ("a commit message", ALLOW, 'git commit -m "docs: say why git push --force is blocked"'),
    ("echo into tee", ALLOW, 'echo "never zpool destroy a live pool" | tee notes.txt'),
    ("PowerShell Select-String", ALLOW, "Select-String -Pattern 'rm -rf|DROP TABLE' -Path *.md"),
    ("PowerShell Write-Host", ALLOW, 'Write-Host "DROP TABLE is blocked by the interlock"'),
    ("a heredoc written to a file", ALLOW, "cat > notes.md <<'EOF'\nrun rm -rf only after listing\nEOF"),
    ("Set-Content with text", ALLOW, "Set-Content -Path notes.txt -Value 'wipefs is irreversible'"),
    ("unquoted echo text", ALLOW, "echo rm -rf is irreversible"),
    ("a read benchmark into /dev/null", ALLOW, 'dd if="$F" of=/dev/null bs=1M count=200'),
    ("issue text piped through grep and head", ALLOW,
     "gh issue view 9 --json body --jq .body | grep -n 'DROP TABLE' | head -5"),
    ("text written to a file, then an unrelated script", ALLOW,
     "echo 'rm -rf only after listing' > notes.txt; python build.py"),
    ("a quoted pipe inside a grep pattern", ALLOW, 'grep -E "zpool (create|destroy)" runbook.md'),
    ("the override, once enumerated", ALLOW,
     "zpool create tank /dev/sdb  # interlock-ok: zpool list shows no pool, disk is blank"),
    ("a non-Bash tool is not our business", ALLOW, None),
]


# The hook reads the user's curated memory when it blocks. A test that reads the real folder depends
# on whatever other sessions have written there, so every case points the hook at a folder that
# holds nothing; the cases that need a memory file build their own.
EMPTY_STORE = os.path.join("does", "not", "exist", "*.md")
NO_MEMORY = dict(os.environ, GNOMONKIT_MEMORY_GLOB=EMPTY_STORE)

FAILED = []


def run(cmd, tool="Bash", env=None):
    payload = ({"tool_name": tool, "tool_input": {"command": cmd}}
               if cmd is not None else {"tool_name": "Read", "tool_input": {}})
    p = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env or NO_MEMORY, timeout=120)
    return p.returncode, p.stderr


def record(ok, want, got, name, err=""):
    """One line per miss, starting with FAILED, so a captured tail names the case and its want/got."""
    if not ok:
        FAILED.append("FAILED: %s: want=%s got=%s%s" % (
            name, want, got, (" stderr=" + repr(err.strip()[-200:])) if err and err.strip() else ""))


fails = 0
print(f"  {'':<4s}{'want':<6s}{'got':<5s}case")
print("  " + "-" * 72)
for name, want, cmd in CASES:
    rc, err = run(cmd)
    ok = rc == want
    fails += 0 if ok else 1
    record(ok, want, rc, name, err)
    print(f"  {'ok ' if ok else 'XX ':<4s}{want:<6d}{rc:<5d}{name}")

# The shell decides what a backtick means: substitution in bash, an escape in PowerShell.
for name, want, cmd, tool in [
    ("bash runs a backtick inside double quotes", BLOCK, 'gh issue comment 1 --body "see `rm -rf /srv/x`"', "Bash"),
    ("PowerShell backtick is an escape", ALLOW, 'gh issue comment 1 --body "rm -rf is blocked`nsee docs"', "PowerShell"),
    ("PowerShell $( ) still runs", BLOCK, 'gh issue comment 1 --body "$(git push --force origin main)"', "PowerShell"),
]:
    rc, err = run(cmd, tool)
    ok = rc == want
    fails += 0 if ok else 1
    record(ok, want, rc, name, err)
    CASES.append((name, want, cmd))
    print(f"  {'ok ' if ok else 'XX ':<4s}{want:<6d}{rc:<5d}{name}")

# The block must survive the lesson store being unavailable -- an interlock that
# fails open when its index is down is not an interlock.
rc, err = run("zpool destroy tank", env=NO_MEMORY)
ok = rc == BLOCK and "enumerate before destroying" in err
fails += 0 if ok else 1
record(ok, BLOCK, rc, "blocks even when the lesson store is unreachable", err)
print(f"  {'ok ' if ok else 'XX ':<4s}{'2':<6s}{rc:<5d}"
      f"blocks even when the lesson store is unreachable")

# A lesson with characters the console cannot show must not turn the block into a crash: the
# command is still refused and the lesson still printed.
with tempfile.TemporaryDirectory() as store:
    with open(os.path.join(store, "lesson.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: lesson\ndescription: zpool destroy tank → enumerate pools first “via” status\n---\n"
                 "zpool destroy tank enumerate pools status\n")
    env = dict(os.environ, GNOMONKIT_MEMORY_GLOB=os.path.join(store, "*.md"), PYTHONIOENCODING="ascii")
    rc, err = run("zpool destroy tank", env=env)
ok = rc == BLOCK and "enumerate before destroying" in err
fails += 0 if ok else 1
record(ok, BLOCK, rc, "blocks when a lesson holds characters the console cannot show", err)
print(f"  {'ok ' if ok else 'XX ':<4s}{'2':<6s}{rc:<5d}"
      f"blocks when a lesson holds characters the console cannot show")

# A payload that cannot be read (truncated, not JSON, bytes the console's codec cannot decode) is matched as raw
# text: an irreversible command in it is refused, anything else goes through, and the interlock-ok comment holds.
_rm = "r" + "m -r" + "f /srv/data"
_full = json.dumps({"tool_name": "Bash", "tool_input": {"command": _rm}}).encode()
RAW_CASES = [
    ("truncated payload naming rm -rf", BLOCK, _full[:-3]),
    ("plain text naming rm -rf", BLOCK, ("not json " + _rm).encode()),
    ("undecodable bytes naming rm -rf", BLOCK, b"\xff\xfe" + _full[:-3]),
    ("a JSON value that is not an object naming rm -rf", BLOCK, json.dumps([_rm]).encode()),
    ("truncated ordinary payload", ALLOW,
     json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls -la"}}).encode()[:-3]),
    ("undecodable ordinary bytes", ALLOW, b"\xff\xfe ls -la"),
    ("empty input", ALLOW, b""),
    ("truncated payload with interlock-ok", ALLOW, _full[:-3] + b" # interlock-ok: listed it"),
]
for name, want, data in RAW_CASES:
    p = subprocess.run([sys.executable, HOOK], input=data, capture_output=True, env=NO_MEMORY, timeout=120)
    ok = p.returncode == want
    fails += 0 if ok else 1
    record(ok, want, p.returncode, name, p.stderr.decode("utf-8", "replace"))
    print(f"  {'ok ' if ok else 'XX ':<4s}{want:<6d}{p.returncode:<5d}{name}")

total = len(CASES) + 2 + len(RAW_CASES)
for line in FAILED:
    print(line)
print(f"\n  {total - fails}/{total}")
sys.exit(1 if fails else 0)
