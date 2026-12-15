"""One-command controls on synthetic inputs. No deployment, API credentials or shared lab data."""

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from experiments.business import demo, intervention, lab, repair, timeline


def read(path):
    return json.loads(path.read_bytes())


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


@pytest.fixture(scope="module")
def cli_run(tmp_path_factory):
    target = tmp_path_factory.mktemp("cart-controls") / "clean"
    # Ignore inherited path variables and site-packages. Neither test imports nor PyYAML are required.
    proc = subprocess.run(
        [sys.executable, "-E", "-S", "-m", "experiments.business.demo", str(target)],
        cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=60, check=True,
    )
    assert "synthetic_contract" in proc.stdout
    return target


def test_cli_controls_and_all_six_official_comparisons(cli_run):
    summary = read(cli_run / "summary.json")
    assert summary["prompt_revision"] == 2 and summary["total"] == 15 and summary["query_limit"] == 4
    assert summary["source"]["kind"] == "synthetic_contract"
    # SHA256 of the normalized five RPC arrays from the pinned v0.10.3 cart lab verification.
    assert summary["source"]["sha256"] == "9dbd9ab436e91e6948880d1adc35cf92f62368f0578673a18fcf19331b987532"
    for policy, (original, closed, fork, queries) in {
        "reference": (15, 15, 15, 0), "latest": (8, 15, 15, 0), "fixed-key": (6, 6, 15, 9),
    }.items():
        root = cli_run / policy
        table = summary["policies"][policy]
        assert read(root / "score.json")["joint"] == table["original"] == original
        for mode, expected, cost in (("closed", closed, 0), ("fork", fork, queries)):
            branch = root / mode
            comparison = repair.compare(cli_run / "batch", root / "original", branch, scorer=timeline.score)
            assert comparison == read(branch / "comparison.json")
            assert table[mode] == {**comparison, "branch_queries": cost}
            assert comparison["joint"] == [original, expected] and comparison["regressed"] == 0
            assert len(list((branch / "reviews").glob("*.json"))) == 15
            score = read(branch / "score.json")
            assert score["joint"] == expected and score["valid"] == 15 and score["queries"] == 60


def test_only_intended_control_steps_differ(cli_run):
    for path in (cli_run / "reference" / "original").glob("*.jsonl"):
        reference = rows(path)
        latest = rows(cli_run / "latest" / "original" / path.name)
        fixed = rows(cli_run / "fixed-key" / "original" / path.name)
        assert reference[:4] == latest[:4] and fixed[:3] == reference[:3]
        final = reference[-1]["request"]
        assert latest[-1]["request"] == {**final, "paid": final["latest"]}
        assert fixed[3]["request"]["op"] == "key"
        if reference[3]["request"]["op"] == "key":
            assert fixed == reference
        else:
            assert fixed[-1]["request"]["events"] == [] and fixed[-1]["request"]["mechanism"] == "insufficient_evidence"
        assert rows(cli_run / "fixed-key" / "closed" / "attempts" / path.name) == fixed
        assert rows(cli_run / "fixed-key" / "fork" / "attempts" / path.name) == reference


def test_private_key_not_required_for_controls_or_intervention_and_no_network(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("offline investigation tried to open a socket or start a child process")

    monkeypatch.setattr(socket, "socket", unexpected)
    monkeypatch.setattr(subprocess, "Popen", unexpected)
    branch = tmp_path / "example"
    result = demo.run(branch, seed=71)
    assert result["policies"]["reference"]["original"] == 15
    batch = branch / "batch"
    (batch / "private" / "answers.json").rename(tmp_path / "withheld.json")
    for policy in demo.POLICIES:
        original = tmp_path / policy
        demo.record(batch, original, policy)
        assert repair.fingerprint(original) == repair.fingerprint(branch / policy / "original")
        replay = tmp_path / (policy + "-branch")
        intervention.run(batch, original, replay, allow_branch=True)
        assert repair.fingerprint(replay / "attempts") == repair.fingerprint(branch / policy / "fork" / "attempts")


def test_explicit_source_and_output_guard(cli_run, tmp_path):
    lab_dir = tmp_path / "lab"
    lab.export(demo.fixtures(), lab_dir)
    out = tmp_path / "demo"
    result = demo.run(out, source=lab_dir)
    assert result["source"]["kind"] == "lab_export"
    assert result["policies"] == read(cli_run / "summary.json")["policies"]
    # Lab aliases are random. The replay transcripts and private score files should nevertheless match.
    for path in cli_run.rglob("*"):
        if path.is_file() and path != cli_run / "summary.json":
            assert path.read_bytes() == (out / path.relative_to(cli_run)).read_bytes()
    with pytest.raises(FileExistsError):
        demo.run(out)
    assert read(out / "summary.json") == result
