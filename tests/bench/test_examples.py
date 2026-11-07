"""The synthetic example rounds the replication guide points at: they load and every command works."""
from pathlib import Path

import pytest

from bench import published
from bench.__main__ import main
from bench.aggregate import family_tally
from bench.report import load_results

EXAMPLES = Path(__file__).resolve().parents[2] / "bench" / "examples"
ROUNDS = ("round-a", "round-b")


@pytest.mark.parametrize("name", ROUNDS)
def test_example_rounds_have_the_published_shape(name):
    results = load_results(EXAMPLES / name / "results.json")
    assert results["schema"] == "gnomonkit-bench/v1"
    assert results["model"].startswith("example-")
    assert results["records"], "an empty example round would make every command look like it worked"
    tally = family_tally(results["records"])
    assert {fam for fam, _ in tally} == {"interjection", "skills", "guards", "precedent"}
    assert all(cell["n"] == 6 for cell in tally.values())
    assert all(r["scenario"].startswith("example-") and r["version"] == "synthetic" for r in results["records"])


def test_report_compare_and_gate_run_on_the_examples(tmp_path, capsys):
    a, b = (str(EXAMPLES / n / "results.json") for n in ROUNDS)
    assert main(["report", a, "--out", str(tmp_path)]) == 0
    assert (tmp_path / "report.html").exists()
    assert "skills" in capsys.readouterr().out
    assert main(["compare", a, b]) == 0
    assert "example-skills-1" in capsys.readouterr().out
    assert main(["gate", b, "--family", "interjection", "--arm", "gnomonkit"]) in (0, 1)


def test_publishing_an_example_round_summarises_it():
    results = load_results(EXAMPLES / "round-a" / "results.json")
    s = published.summary(results, "2026-01-15")
    assert s["tally"]["interjection"]["gnomonkit"] == [4, 6]
    assert s["tally"]["precedent"].get("gnomonkit") is None
