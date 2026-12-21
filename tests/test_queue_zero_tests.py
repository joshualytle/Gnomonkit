"""A `--kind test` queue job that ran no tests is a failure, never a plain pass (#901).

Synthetic output and throwaway commands only; every test uses its own GNOMONKIT_HOME (test_job_queue's fixture).
"""
import sys

import pytest

from test_job_queue import GB, Q, cfg, home, job  # noqa: F401 - home is the autouse fixture

from gnomonkit_cmds import _testcount as TC  # noqa: E402
from timing_bounds import bound  # noqa: E402

NO_PYTEST = "ModuleNotFoundError: No module named " + "'pytest'"


@pytest.mark.parametrize("text,want", [
    (NO_PYTEST + "\n", "could not be started"),
    ("/usr/bin/python3: No module named pytest\n", "could not be started"),
    ("collected 0 items\n\n============ no tests ran in 0.01s ============\n", "ran no tests"),
    ("no tests ran in 0.02s\n", "ran no tests"),
    ("collected 9 items / 9 deselected\n\n===== 9 deselected in 0.05s =====\n", "ran no tests"),
    ("\nRan 0 tests in 0.000s\n\nOK\n", "unittest ran 0 tests"),
    ("No tests found, exiting with code 0\n", "found no tests"),
    ("ok  \tdemo/pkg\t0.002s [no tests to run]\n", "no tests to run"),         # go with a filter matching nothing
    ("?   \tdemo/pkg\t[no test files]\n", "no test files"),
    ("\x1b[33m=== no tests ran in 0.01s ===\x1b[0m\n", "ran no tests"),        # coloured output
    # cargo and mocha: a filter that matched nothing
    ("running 0 tests\n\ntest result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 7 filtered out\n",
     "ran no tests"),
    ("\n  0 passing (2ms)\n\n", "ran no tests"),
    ("pkg-a: No tests found, exiting with code 0\n", "found no tests"),          # a monorepo prefix
    ("@scope/pkg-a:test: No tests found, exiting with code 0\n", "found no tests"),   # a turbo prefix
])
def test_output_that_shows_no_test_ran_has_a_verdict(text, want):
    assert want in (TC.verdict(text) or "")


@pytest.mark.parametrize("text", [
    "....\n4 passed in 0.10s\n",
    "======= 3 passed, 1 skipped, 2 warnings in 1.20s =======\n",
    "1 failed, 2 passed in 0.30s\n",
    "\nRan 12 tests in 0.004s\n\nOK\n",
    "running 3 tests\ntest result: ok. 3 passed; 0 failed\n",
    "Tests:       5 passed, 5 total\n",
    "== 2 skipped in 0.01s ==\n",                                   # every test skipped: left to the exit code
    # a fallback: the first interpreter has no runner, the second runs the tests
    "/usr/bin/python3: No module named pytest\n=== 50 passed in 3.00s ===\n",
    "ok  \tdemo/pkg\t0.004s\nok  \tdemo/other\t(cached)\n",
    "  12/12 checks ok\n",                                           # a custom script the rules do not know
    "",
    # two runs in one job, one of them empty: tests still ran
    "collected 0 items\nno tests ran in 0.01s\n" + "8 passed in 0.20s\n",
    # a run with tests next to an empty one, for every runner with a zero marker
    "No test is available in C:/x/Lib.dll.\nPassed!  - Failed:     0, Passed:    42, Skipped:     0, Total:    42\n",
    "pkg-a: No tests found, exiting with code 0\n Test Files  3 passed (3)\n      Tests  12 passed (12)\n",
    "collected 0 items\n=== 5 passed in 0.12 seconds ===\n",                     # old pytest summary
    "running 0 tests\ntest result: ok. 0 passed; 0 failed\nrunning 4 tests\ntest result: ok. 4 passed; 0 failed\n",
    "  0 passing (1ms)\n  6 passing (9ms)\n",
    "  0 passing (3ms)\n  4 pending\n",                     # every mocha test pending: left alone, as all-skipped
    # a custom script whose own output quotes a marker or names a module that starts like a runner
    "case: renders 'No tests found' banner ... ok\n17/17 ok\n",
    "warning: No module named 'pytest_benchmark', benchmarks skipped\nall 40 checks ok\n",
    "warning: No module named pytest_mock\nall 40 checks ok\n",
    "No module named 'toxiproxy'\n",
    "No module named 'unittest_data_provider'\n",
])
def test_output_that_shows_tests_ran_or_cannot_tell_has_none(text):
    assert TC.verdict(text) is None


def _py(code):
    return [sys.executable, "-c", code]


SAID = []                 # what the queue itself said about the last job (its result line)


def _run(cmd, kind="test"):
    import io
    buf = io.StringIO()
    rc = Q.run_in_slot(job("tests", cmd=list(cmd), kind=kind), cfg(), list(cmd), free_fn=lambda: 64 * GB,
                       plan_fn=dict, out=buf)
    SAID[:] = [buf.getvalue()]
    return rc


def test_a_test_job_that_exits_0_without_its_runner_is_a_failure(capfd):
    # The interpreter cannot import the runner and a pipe hid the error's exit code: the command exits 0.
    rc = _run(_py("import sys; sys.stderr.write(%r + '\\n'); sys.exit(0)" % NO_PYTEST))
    out, err = capfd.readouterr()
    assert rc == Q.NO_TESTS_RC != 0
    assert NO_PYTEST in err                                          # the command's own output passes through
    assert "RAN NO TESTS" in SAID[0] and "could not be started" in SAID[0]
    e = Q.read_log()[-1]
    assert e["outcome"] == "failed" and e["rc"] == Q.NO_TESTS_RC and "ran no tests" in e["finding"]
    assert any("ran no tests" in line for line in Q.text_lines(Q.snapshot()))
    assert not list((home_dir() / "queue").glob("tests-*.out"))     # the kept tail is removed


def home_dir():
    import os
    from pathlib import Path
    return Path(os.environ["GNOMONKIT_HOME"])


def test_a_test_job_that_collected_nothing_is_a_failure(capfd):
    rc = _run(_py("print('collected 0 items'); print(); print('=== no tests ran in 0.01s ===')"))
    out, err = capfd.readouterr()
    assert rc == Q.NO_TESTS_RC and "collected 0 items" in out and "RAN NO TESTS" in SAID[0]


def test_a_real_pytest_run_with_nothing_to_collect_is_named(tmp_path, capfd):
    empty = tmp_path / "no_tests_here"
    empty.mkdir()
    ini = empty / "pytest.ini"                 # its own root: never the caller's ini on another drive
    ini.write_text("[pytest]\n", encoding="utf-8")
    rc = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(ini),
               "--rootdir", str(empty), str(empty)])
    assert rc == 5                                                   # pytest's own "no tests collected" code stays
    assert "ran no tests" in SAID[0] and "ran no tests" in Q.read_log()[-1]["finding"]


def test_a_test_job_that_ran_tests_keeps_its_exit_code(capfd):
    assert _run(_py("print('3 passed in 0.10s')")) == 0
    first = SAID[0]
    assert _run(_py("import sys; print('1 failed, 2 passed in 0.10s'); sys.exit(1)")) == 1
    out, err = capfd.readouterr()
    assert "3 passed" in out and "RAN NO TESTS" not in first and "RAN NO TESTS" not in SAID[0]
    assert not Q.read_log()[-2].get("finding") and not Q.read_log()[-1].get("finding")


def test_another_kind_of_job_is_not_judged(capfd):
    assert _run(_py("print('collected 0 items')"), kind="build") == 0
    assert Q.read_log()[-1]["outcome"] == "ok"


def test_a_shell_line_test_job_runs_through_the_shell(capfd):
    line = '"%s" -c "print(4 * 11)"' % sys.executable      # no inner quotes: the same under sh and cmd
    assert _run([line]) == 0
    assert "44" in capfd.readouterr().out


def test_the_relay_keeps_the_exit_code_and_a_bounded_tail(tmp_path, capfd):
    out = tmp_path / "tail.out"
    rc = TC.relay(str(out), _py("import sys; sys.stdout.write('x' * %d); sys.exit(7)" % (TC.TAIL_BYTES * 3)))
    assert rc == 7
    assert 0 < len(out.read_bytes()) <= TC.TAIL_BYTES
    assert TC.relay(str(out), ["no-such-program-for-the-relay-test", "arg"]) == 127


def test_the_relay_drains_the_command_when_its_own_output_is_gone(tmp_path, monkeypatch):
    # No stdout to pass output to (a relay started with no handles): the pipe is still read, so a command
    # writing more than a pipe holds ends instead of blocking for ever.
    monkeypatch.setattr(sys, "stdout", None)
    out = tmp_path / "tail.out"
    rc = TC.relay(str(out), _py("import sys; sys.stdout.write('y' * %d)" % (TC.TAIL_BYTES * 4)))
    assert rc == 0 and len(out.read_bytes()) == TC.TAIL_BYTES


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals: the queue ends a job by its pid there")
def test_a_stop_sent_to_the_relay_ends_the_command_too(tmp_path):
    import os
    import signal
    import subprocess
    import time
    pidfile = tmp_path / "child.pid"
    code = "import os, time; open(%r, 'w').write(str(os.getpid())); time.sleep(60)" % str(pidfile)
    relay = subprocess.Popen([sys.executable, TC.__file__, str(tmp_path / "t.out"), "--"] + _py(code))
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text():
            break
        time.sleep(0.05)
    child = int(pidfile.read_text())
    relay.send_signal(signal.SIGTERM)
    assert relay.wait(20) == 128 + signal.SIGTERM
    for _ in range(100):
        try:
            os.kill(child, 0)
        except OSError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the test command outlived the relay")


def test_an_old_left_behind_tail_is_swept(capfd):
    import os
    import time
    folder = home_dir() / "queue"
    folder.mkdir(parents=True, exist_ok=True)
    stale = folder / "tests-9-99.out"
    stale.write_text("x", encoding="utf-8")
    os.utime(stale, (time.time() - 2 * 86400,) * 2)
    _run(_py("print('2 passed in 0.10s')"))
    assert not stale.exists()


@pytest.mark.parametrize("rc,nt,want", [
    (0, True, 0), (1, True, 1), (0xC0000005, True, 0xC0000005 - 2 ** 32), (0xC000013A, True, 0xC000013A - 2 ** 32),
    (0xFFFFFFFF, True, -1), (3, False, 3), (143, False, 143),
])
def test_an_exit_code_above_the_signed_range_keeps_its_value(rc, nt, want):
    # Windows reports an NTSTATUS crash code unsigned; sys.exit() with it would exit 0xFFFFFFFF ("stopped").
    assert TC.exit_status(rc, nt=nt) == want


@pytest.mark.skipif(sys.platform != "win32", reason="NTSTATUS exit codes exist on Windows only")
def test_a_crashed_test_command_keeps_its_ntstatus_code_through_the_relay(tmp_path):
    import subprocess
    code = "import ctypes; ctypes.windll.kernel32.ExitProcess(0xC0000005)"
    r = subprocess.run([sys.executable, TC.__file__, str(tmp_path / "t.out"), "--"] + _py(code))
    assert r.returncode == 0xC0000005


def test_the_tail_keeper_stays_fast_on_many_small_chunks(tmp_path):
    import io
    import threading
    import time
    data = b"".join(b"line %07d of a verbose test run\n" % i for i in range(200000))
    src = io.BytesIO(data)
    src.read1 = lambda n, _r=src.read: _r(40)                       # one short line per read, as unbuffered
    tail = TC.Tail()
    t0 = time.perf_counter()
    TC._pump(src, None, tail, threading.Lock())
    assert time.perf_counter() - t0 < bound(2.0)
    assert tail.value() == data[-TC.TAIL_BYTES:]


def test_a_summary_split_by_the_other_pipe_is_still_read(tmp_path):
    # stdout's summary and stderr's noise arrive interleaved: each pipe keeps its own tail.
    code = ("import sys\n"
            "sys.stdout.write('collected 0 items\\n'); sys.stdout.flush()\n"
            "sys.stdout.write('=== 3 pas'); sys.stdout.flush()\n"
            "sys.stderr.write('noise\\n'); sys.stderr.flush()\n"
            "sys.stdout.write('sed in 0.1s ===\\n'); sys.stdout.flush()\n")
    out = tmp_path / "t.out"
    assert TC.relay(str(out), _py(code)) == 0
    assert TC.verdict(TC.read_tail(str(out))) is None


def test_a_window_test_job_is_run_as_it_is(capfd):
    # A window job keeps its show-window options on its own process: it is not wrapped in the relay.
    cmd = _py("print('collected 0 items')")
    j = job("tests", cmd=list(cmd), kind="test")
    assert Q.count_tests(dict(j, window=True), list(cmd), {}) == (list(cmd), None)
    assert Q.count_tests(j, list(cmd), {"window": True}) == (list(cmd), None)
    assert Q.count_tests(j, list(cmd), {"minimized": True}) == (list(cmd), None)


def test_a_test_job_without_a_window_on_the_console_fallback_is_still_judged(capfd):
    # The console fallback (no hidden desktop during play) also runs jobs with no window: those are judged.
    cmd = _py("print('collected 0 items')")
    run, counted = Q.count_tests(job("tests", cmd=list(cmd), kind="test"), list(cmd), {"console": True})
    assert counted and run[-len(cmd):] == list(cmd)
