"""The README's benchmark tables must be exactly what the committed results say."""

from pathlib import Path

from lopa import bench

ROOT = Path(__file__).resolve().parent.parent


def test_summary_regenerates_from_results(monkeypatch):
    monkeypatch.chdir(ROOT)
    committed = (ROOT / "bench" / "results" / "summary.md").read_text(encoding="utf-8")
    assert bench.summary() == committed, "bench/results/summary.md is stale: run `lopa bench summary`"


def test_readme_embeds_the_current_summary():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    start, end = "<!-- bench:start -->", "<!-- bench:end -->"
    assert start in readme and end in readme
    block = readme.split(start, 1)[1].split(end, 1)[0].strip()
    summary = (ROOT / "bench" / "results" / "summary.md").read_text(encoding="utf-8")
    body = summary.split("\n", 3)[3].strip()  # drop the generated header lines
    assert block == body, "README benchmark section differs from bench/results/summary.md"
