#!/usr/bin/env python3
"""Split the test suite across parallel CI jobs.

Each test item (a function, or one parametrized case) belongs to exactly one shard, chosen by a stable
hash of its node id, so a shard's share does not change when tests are added elsewhere and no test can
be left out of every shard. tests/conftest.py applies it when GNOMONKIT_TEST_SHARD is set to `i/N`
(1-based, for example `2/4`); with it unset the whole suite runs, as it does locally.

tests/test_ci_shard.py proves every collected test lands in exactly one shard and that gates.yml runs
every shard.
"""
import hashlib


def shard_of(nodeid, total):
    """The 1-based shard (1..total) a test node id belongs to."""
    return int(hashlib.sha256(nodeid.encode("utf-8")).hexdigest(), 16) % total + 1


def parse(spec):
    """`i/N` -> (i, N); raises ValueError for anything else."""
    index, _, total = spec.partition("/")
    index, total = int(index), int(total)
    if total < 1 or not 1 <= index <= total:
        raise ValueError("bad shard %r: want i/N with 1 <= i <= N" % spec)
    return index, total
