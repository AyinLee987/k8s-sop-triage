"""Exercise slow checkout counts through the same offline pilot, journal and laptop stubs."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import test_route_count_batch as full
from test_laptop_samples import LAPTOP
from test_route_snapshot import done, poll

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import log_assertions, route_prompt, sample_match

stub_pilot, experiment, trial = full.stub_pilot, full.experiment, full.trial
FLAG = "--slow-checkout-count"


@pytest.mark.parametrize("available", [True, False])
def test_no_orders_and_unavailable_statistics_are_distinct_single_poll_results(trial, available):
    trial.available = available
    assert trial.invoke(FLAG) == trial.invoke(FLAG) == 0
    assert trial.polls == [True] and len(trial.asks) == 1
    (child,) = trial.pilots
    (ask,) = trial.asks
    assert child.count(FLAG) == 1 and full.FLAG not in child and FLAG not in ask
    raw = json.loads((trial.out / "S01-r1.json").read_bytes())
    index = json.loads((trial.out / "runs.jsonl").read_bytes())
    plan = json.loads((trial.out / ".batch/plan.json").read_bytes())["plan"]
    assert route_prompt.valid_record(raw)
    assert plan[full.MODE] == index[full.MODE] == raw[full.MODE] == route_prompt.COMPACT_MODE
    assert "route_counts" not in index and "route_counts" not in plan
    assert index[full.AVAILABLE] is available and index["grade"] is not None
    assert raw["prompt"] == ask[ask.index("ask") + 1]
    assert route_prompt.HEADER not in raw["prompt"]
    assert raw["route_counts"] == ({"version": 1, "slow_orders": 0} if available else None)
    assert ("共 0 笔。" if available else "缺失值不能当成零") in raw["prompt"]
    summary = (trial.out / "summary.md").read_text(encoding="utf8")
    assert f"Slow checkout counts were available for {int(available)}/1" in summary
    with pytest.raises(SystemExit, match="no failed or interrupted run"):
        trial.invoke(FLAG, "--retry-failed")
    assert len(trial.asks) == 1


def test_optional_projection_failure_never_exposes_the_input_table_or_restarts(trial, monkeypatch, capsys):
    def broken(*args):
        raise RuntimeError("private-payload")

    monkeypatch.setattr(route_prompt, "compact", broken)
    assert trial.invoke(FLAG) == 0
    assert trial.polls == [True] and len(trial.asks) == 1
    artifact = (trial.out / "S01-r1.json").read_text(encoding="utf8")
    raw = json.loads(artifact)
    assert raw["route_counts"] is None and route_prompt.valid_record(raw)
    assert route_prompt.HEADER not in artifact and "ge180_5xx" not in artifact
    assert "private-payload" not in artifact + str(capsys.readouterr())


@pytest.fixture(scope="module")
def threshold_sample():
    # Run the synthetic monitor before the per-test CLI fixture replaces observe().
    return poll(
        done(1, "POST /cart/checkout", 179),
        done(2, "POST /cart/checkout", 180, 500),
        done(3, "POST /cart/checkout", 181),
        done(4, "GET /cart", 350),
    )


def test_threshold_and_failure_are_visible_but_route_breakdown_stays_out(
    threshold_sample, trial, monkeypatch, tmp_path
):
    stats, rows, body = threshold_sample
    published = []

    def observe(*args, on_sample, **kwargs):
        trial.polls.append(True)
        on_sample(stats, rows, body)
        return stats

    monkeypatch.setattr(pilot.remediate, "observe", observe)
    monkeypatch.setattr(sample_match, "publish", lambda path, raw, sample: published.append((raw, sample)))
    monkeypatch.setattr(sample_match, "restore", lambda *_: {})
    assert (
        trial.invoke(FLAG, "--prompt", "v4", "--log-assertions", "--sample-dir", str(tmp_path / "samples")) == 0
    )
    assert trial.polls == [True]
    ((raw, sample),) = published
    assert isinstance(sample, sample_match.Sample) and raw["before"] == stats
    assert raw["route_counts"] == {"version": 1, "slow_orders": 2}
    suffix = "同批前端 HTTP 完成记录中，下单尝试耗时 ≥180 毫秒的共 2 笔。"
    assert raw["prompt"].endswith(log_assertions.INSTRUCTION + "\n\n" + suffix)
    assert raw == json.loads((trial.out / "S01-r1.json").read_bytes())
    assert not any(
        item in json.dumps(raw, ensure_ascii=False)
        for item in ("private-visitor", "private-1", "ge180_5xx", route_prompt.HEADER)
    )


@pytest.mark.parametrize(
    "change,prompt",
    [
        ({"pool": "test"}, "auto"),
        ({"pool": "val"}, "v4"),
        ({"split": "holdout"}, "auto"),
        ({"app": "other"}, "auto"),
        ({"bank": 3}, "v4"),
        ({"bank": 5}, "v4"),
        ({}, "v3"),
    ],
)
def test_learning_only_in_both_entry_points_before_any_cost(trial, change, prompt, monkeypatch):
    trial.scenarios.append({**trial.scenarios[0], "id": "S02", **change})
    with pytest.raises(SystemExit, match=FLAG):
        trial.invoke(FLAG, "--finalize", "--scenarios", "S01,S02", "--prompt", prompt)
    monkeypatch.setattr(sys, "argv", ["pilot", "S02", FLAG, "--allow-test", "--prompt", prompt])
    with pytest.raises(SystemExit, match=FLAG):
        pilot.main()
    assert not trial.out.exists() and not trial.lifecycle and not trial.asks and not trial.pilots


def test_exclusive_modes_and_legacy_rejected_before_setup(trial, monkeypatch):
    for other in (full.FLAG, "--accept-legacy"):
        with pytest.raises(SystemExit) as exc:
            trial.invoke(FLAG, other)
        assert exc.value.code == 2
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", FLAG, full.FLAG])
    with pytest.raises(SystemExit) as exc:
        pilot.main()
    assert exc.value.code == 2
    with pytest.raises(ValueError, match=FLAG):
        batch._route_count_mode(True, True)
    assert not trial.out.exists() and not trial.lifecycle and not trial.pilots


@pytest.mark.parametrize("start,change", [(FLAG, full.FLAG), (full.FLAG, FLAG), (FLAG, None), (None, FLAG)])
def test_publication_and_resume_bind_the_selected_view(trial, start, change, monkeypatch):
    publish = batch.Journal.publish

    def interrupted(journal, shard, *args):
        if (journal.directory / f"ready-{shard}.json").exists():
            raise RuntimeError("synthetic interruption")
        return publish(journal, shard, *args)

    flags = [start] if start else []
    other = [change] if change else []
    with monkeypatch.context() as m:
        m.setattr(batch.Journal, "publish", interrupted)
        with pytest.raises(RuntimeError, match="interruption"):
            trial.invoke(*flags)
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(*other)
    assert trial.invoke(*flags) == 0
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(*other, "--repeats", "2")
    if start == FLAG:
        monkeypatch.setattr(route_prompt, "COMPACT_MODE", "future-checkout-mode")
        with pytest.raises(SystemExit, match="parameters changed"):
            trial.invoke(FLAG, "--repeats", "2")
    assert len(trial.pilots) == len(trial.asks) == 1


@pytest.mark.parametrize(
    "change,reason",
    [
        ("full", "unexpected_route_count_mode"),
        ("stripped", "unexpected_route_count_mode"),
        ("full_data", "invalid_route_counts"),
        ("full_text", "invalid_route_counts"),
        ("wrong_revision", "unexpected_prompt_version"),
        ("dropped", "invalid_route_counts"),
    ],
)
def test_misbound_child_receipt_preserves_usage_and_stops_before_grading(trial, monkeypatch, change, reason):
    run = subprocess.run

    def child(cmd, **kwargs):
        proc = run(cmd, **kwargs)
        path = Path(cmd[cmd.index("--out") + 1])
        raw = json.loads(path.read_bytes())
        if change in ("full", "full_data"):
            raw["route_counts"] = trial.counts
        if change in ("full", "full_text"):
            prefix = raw["prompt"].rsplit("\n\n", 1)[0]
            raw["prompt"] = prefix + "\n\n" + route_prompt.section(trial.stats, trial.counts)
        if change == "full":
            raw[full.MODE] = route_prompt.MODE
            assert route_prompt.valid_record(raw)
        if change == "stripped":
            del raw[full.MODE], raw["route_counts"]
        if change == "wrong_revision":
            raw["prompt_version"] = "v3"
        if change == "dropped":
            raw["route_counts"] = None
        path.write_text(json.dumps(raw), encoding="utf8")
        return proc

    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("unexpected grading"))
    assert trial.invoke(FLAG, "--repeats", "2") == 1
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    assert (row["error"], row["total_tokens"], row["grade"]) == (reason, 17, None)
    assert full.AVAILABLE not in row and not (trial.out / "S01-r1.json").exists()
    assert len(trial.asks) == 1 and trial.lifecycle[-1] == "reset"


def test_failed_attempt_keeps_the_compact_projection_only(trial, monkeypatch):
    monkeypatch.setattr(
        pilot.holmes_io, "run_cli", lambda *_: {"error": "holmes_timeout", "exit": None, "total_tokens": 23}
    )
    assert trial.invoke(FLAG) == 1
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    raw = json.loads((batch.REPO / row["answer_file"]).read_bytes())
    assert (
        raw["route_counts"] == {"version": 1, "slow_orders": 0} and raw[full.MODE] == route_prompt.COMPACT_MODE
    )
    assert row["error"] == "pilot_exit" and row["total_tokens"] == 23 and row["usage_incomplete"]
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(full.FLAG, "--retry-failed")
    assert len(trial.pilots) == 1


def test_laptop_compact_switch_is_exclusive_and_only_for_pilot_or_batch():
    assert "[switch]$SlowCheckoutCount," in LAPTOP
    assert LAPTOP.index('throw "SlowCheckoutCount') < LAPTOP.index("Resolve-ClusterConfig")
    assert LAPTOP.count(FLAG) == 1
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("no local PowerShell interpreter")
    head = LAPTOP[LAPTOP.index("[CmdletBinding()]") : LAPTOP.index("$Repo =")]
    args = LAPTOP[LAPTOP.index("$runArgs = @()") : LAPTOP.index("$tty =")]
    source = "\n".join(line for line in (head + args).splitlines() if not line.lstrip().startswith("#"))
    script = r"""
$ErrorActionPreference = 'Stop'
$source = [Console]::In.ReadToEnd()
$tokens = $errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count -or $source -match 'docker|kubectl|python|Resolve-ClusterConfig|\$env:') { throw 'unsafe block' }
foreach ($cmd in $tree.FindAll({param($n) $n -is [System.Management.Automation.Language.CommandAst]}, $true)) {
    if ($cmd.GetCommandName() -ne 'Need') { throw 'unexpected command' }
}
$plan = [scriptblock]::Create($source + [Environment]::NewLine + '$runArgs')
foreach ($mode in 'pilot','batch') {
    $options = @{Action=$mode; SampleSummary=$true; Prompt='v4'; LogAssertions=$true}
    $base = @(& $plan @options)
    if ($base -contains '--slow-checkout-count') { throw 'default changed' }
    $extra = @(& $plan @options -SlowCheckoutCount)
    if (($extra -join '|') -ne (($base -join '|') + '|--slow-checkout-count')) { throw 'wrong forwarding' }
}
foreach ($bad in @(@{Action='check'}, @{Action='batch';AcceptLegacy=$true},
                    @{Action='pilot';RouteCounts=$true}, @{Action='batch';Prompt='v3'})) {
    try { & $plan @bad -SlowCheckoutCount; throw 'unsafe combination accepted' }
    catch { if ($_.Exception.Message -notlike 'SlowCheckoutCount*') { throw } }
}
Write-Output 'ok'
"""
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", script],
        input=source,
        capture_output=True,
        encoding="utf8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr
