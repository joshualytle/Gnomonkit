"""Shared test settings.

The owner-queue lookup (`dispatch list`, `board`) asks GitHub through `gh` about every repository the
sessions in view work in. No test may reach the real GitHub, so it is off everywhere; the tests that
exercise it turn it on against a fake `gh` (tests/fake_gh.py) with `monkeypatch.setenv`.
"""
import pytest


@pytest.fixture(autouse=True)
def _owner_queue_off(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "off")
