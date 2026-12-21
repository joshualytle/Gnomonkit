"""Wall-clock bounds for tests that must time something (#959).

A test that can assert its property directly (a count of reads or calls) does that instead. Some properties are
time itself: a guard must decide inside its hook's timeout, a pattern must not backtrack for seconds. Those tests
keep a bound, but a shared CI runner under load ran bounds of one second at 1.2 to 1.3 s, so they failed although
nothing regressed. LOADED_RUNNER widens such a bound five times: about four times the worst overrun seen, while the
regressions these tests exist for are quadratic or worse (seconds per 30 KB, or past the hook's timeout) and miss a
five-times bound by far. A test whose bound also has to stay under another limit (a child's sleep, a hook timeout,
a wait it must not do) says so and uses its own number.
"""
LOADED_RUNNER = 5


def bound(seconds: float) -> float:
    """`seconds`, the time the code takes on an idle machine with room to spare, widened for a loaded runner."""
    return seconds * LOADED_RUNNER
