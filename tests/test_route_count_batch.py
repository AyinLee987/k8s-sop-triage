"""Offline pilot handoff, journal recovery and launcher forwarding for route counts."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import test_log_feedback_cli as stubs
from test_laptop_samples import LAPTOP
from test_route_snapshot import done, poll

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import log_assertions, route_prompt, route_snapshot, sample_match

stub_pilot, experiment = stubs.stub_pilot, stubs.experiment
FLAG = "--route-counts"
MODE = "route_count_mode"
AVAILABLE = "route_counts_available"


@pytest.fixture
def trial(experiment, monkeypatch):
    (scenario,) = pilot.load_scenarios()
    scenario.update(app="boutique", bank=4, pool="learn", split="dev")
    experiment.scenarios = [scenario]
    for module in (batch, pilot):
        monkeypatch.setattr(module, "load_scenarios", lambda **kw: experiment.scenarios)
    stats, rows, text = poll(done(1, "POST /cart", 1, 302), done(2, "GET /cart", 180, 200))
    experiment.stats = stats
    experiment.counts = route_snapshot.capture(stats, rows, text)
    assert experiment.counts is not None
    experiment.available = True
    experiment.polls = []

    def observe(*args, on_sample=None, **kw):
        experiment.polls.append(on_sample is not None)
        if on_sample is not None:
            on_sample(stats, rows, text if experiment.available else "")
        return stats

    monkeypatch.setattr(pilot.remediate, "observe", observe)
    monkeypatch.setattr(pilot, "holmes_overrides", lambda version: ({}, []))
    return experiment


@pytest.mark.parametrize(
    "flags,available",
    [
        ([], True),
        ([FLAG], True),
        ([FLAG], False),
        ([FLAG, "--prompt", "v4", "--log-assertions", stubs.FEEDBACK, stubs.WINDOW], True),
    ],
)
def test_optional_counts_use_one_poll_and_no_retry_when_unavailable(trial, flags, available):
    trial.available = available
    enabled = FLAG in flags
    assert trial.invoke(*flags) == trial.invoke(*flags) == 0
    if not available:
        with pytest.raises(SystemExit, match="no failed or interrupted run"):
            trial.invoke(*flags, "--retry-failed")
    assert trial.polls == [enabled]
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    (pilot_cmd,) = trial.pilots
    (ask,) = trial.asks
    assert pilot_cmd.count(FLAG) == int(enabled) and FLAG not in ask
    assert trial.preflight == [flag for flag in (stubs.WINDOW, stubs.FEEDBACK) if flag in flags]
    artifact = json.loads((trial.out / "S01-r1.json").read_bytes())
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    plan = json.loads((trial.out / ".batch/plan.json").read_bytes())["plan"]
    summary = (trial.out / "summary.md").read_text(encoding="utf8")
    for item in (plan, row, artifact):
        assert (MODE in item) is enabled
        assert item.get(MODE) == (route_prompt.MODE if enabled else None)
    assert "route_counts" not in row and "route_counts" not in plan
    assert AVAILABLE not in plan and AVAILABLE not in artifact
    assert row["grade"] is not None and not row.get("error")
    assert artifact["prompt"] == ask[ask.index("ask") + 1]
    if enabled:
        assert route_prompt.valid_record(artifact)
        assert artifact["route_counts"] == (trial.counts if available else None)
        assert row[AVAILABLE] is available
        assert f"Route counts were available for {int(available)}/1" in summary
        if "--log-assertions" in flags:
            assert row["log_assertion_mode"] == log_assertions.MODE
            assert artifact["prompt"].endswith(
                log_assertions.INSTRUCTION + "\n\n" + route_prompt.section(trial.stats, trial.counts)
            )
    else:
        assert AVAILABLE not in row and "route_counts" not in artifact
        assert route_prompt.HEADER not in artifact["prompt"] and "Route counts" not in summary
    other = [f for f in flags if f != FLAG] if enabled else [FLAG]
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(*other, "--repeats", "2")
    assert len(trial.pilots) == len(trial.asks) == 1


def test_sample_summary_and_expanded_batch_share_the_original_poll(trial, monkeypatch, tmp_path):
    samples = tmp_path / "samples"
    saved, restored = [], []
    monkeypatch.setattr(sample_match, "publish", lambda path, data, sample: saved.append((path, data)))
    monkeypatch.setattr(sample_match, "restore", lambda path, data: restored.append((path, data)) or {})
    flags = [FLAG, "--sample-dir", str(samples)]
    assert trial.invoke(*flags) == 0
    trial.available = False
    assert trial.invoke(*flags, "--repeats", "2") == 0
    assert trial.polls == [True, True] and len(trial.asks) == 2
    assert len(saved) == len(restored) == 2
    assert all(path == samples and route_prompt.valid_record(data) for path, data in saved + restored)
    rows = [json.loads(line) for line in (trial.out / "runs.jsonl").read_bytes().splitlines()]
    assert [r[AVAILABLE] for r in rows] == [True, False]
    assert "Route counts were available for 1/2" in (trial.out / "summary.md").read_text(encoding="utf8")


@pytest.mark.parametrize(
    "patch,prompt",
    [
        ({"app": "other"}, "v4"),
        ({"bank": 3}, "v4"),
        ({"bank": 5}, "auto"),
        ({"pool": "val"}, "auto"),
        ({"pool": "test"}, "v4"),
        ({"split": "holdout"}, "auto"),
        ({}, "v2"),
        ({}, "v3"),
    ],
)
def test_mixed_plan_is_rejected_before_any_start_even_with_finalize(trial, patch, prompt):
    trial.scenarios.append({**trial.scenarios[0], "id": "S02", **patch})
    with pytest.raises(SystemExit, match=FLAG):
        trial.invoke(FLAG, "--finalize", "--scenarios", "S01,S02", "--prompt", prompt)
    assert not trial.out.exists() and not trial.pilots


def test_no_legacy_adoption_in_either_direction(trial):
    with pytest.raises(SystemExit) as exc:
        trial.invoke(FLAG, "--accept-legacy")
    assert exc.value.code == 2 and not trial.out.exists()
    trial.out.mkdir(parents=True)
    old = trial.out / "S01-r1.json"
    old.write_text(json.dumps({"result": "synthetic", "route_counts": None}), encoding="utf8")
    row = {
        "scenario": "S01",
        "repeat": 1,
        "exit": 0,
        "before": trial.stats,
        "answer_file": str(old.relative_to(batch.REPO)),
    }
    index = trial.out / "runs.jsonl"
    index.write_text(json.dumps(row), encoding="utf8")
    with pytest.raises(SystemExit, match="new tag"):
        trial.invoke(FLAG)
    with pytest.raises(SystemExit, match="historical route count"):
        trial.invoke("--accept-legacy")
    index.write_text(json.dumps({**row, MODE: None}), encoding="utf8")
    with pytest.raises(SystemExit, match="route count"):
        trial.invoke()
    assert not trial.pilots and not (trial.out / ".batch/plan.json").exists()


@pytest.mark.parametrize(
    "enabled,change,error",
    [
        (False, {MODE: None}, "unexpected_route_count_mode"),
        (False, {"prompt": "test " + route_prompt.HEADER}, "unexpected_route_count_mode"),
        (True, {AVAILABLE: False}, "invalid_route_counts"),
        (False, {"route_counts": None}, "unexpected_route_count_mode"),
        (False, {MODE: "stale"}, "unexpected_route_count_mode"),
        (True, {MODE: None}, "unexpected_route_count_mode"),
        (True, {"prompt_version": "v3"}, "unexpected_prompt_version"),
        (True, {"prompt": "not bound"}, "invalid_route_counts"),
        (True, {"route_counts": None}, "invalid_route_counts"),
        (True, {"route_counts": {}}, "invalid_route_counts"),
        (True, {"before": None}, "invalid_route_counts"),
        (True, {}, "invalid_route_counts"),
    ],
)
def test_bad_receipt_keeps_usage_but_stops_without_publishing(trial, monkeypatch, enabled, change, error):
    def child(cmd, **kw):
        trial.pilots.append(cmd)
        data = {"result": "synthetic", "total_tokens": 31, "prompt_version": "v4"}
        if enabled:
            prompt = pilot.build_prompt(trial.scenarios[0], "test", "prod", trial.stats, "v4")
            data.update(
                route_count_mode=route_prompt.MODE,
                before=trial.stats,
                route_counts=trial.counts,
                prompt=prompt + "\n\n" + route_prompt.section(trial.stats, trial.counts),
            )
            if not change:
                data.pop("route_counts")
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps({**data, **change}), encoding="utf8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("unexpected grading"))
    assert trial.invoke(*([FLAG] if enabled else []), "--repeats", "2") == 1
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    assert (row["error"], row["total_tokens"], row["grade"]) == (error, 31, None)
    assert AVAILABLE not in row and len(trial.pilots) == 1 and not (trial.out / "S01-r1.json").exists()


def test_failed_pilot_is_not_a_missing_counts_success(trial, monkeypatch):
    monkeypatch.setattr(
        pilot.holmes_io,
        "run_cli",
        lambda *a: {
            "error": "holmes_timeout",
            "exit": None,
            "total_tokens": 19,
            "usage_incomplete": True,
        },
    )
    assert trial.invoke(FLAG) == 1
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    assert row["error"] == "pilot_exit" and row["total_tokens"] == 19 and row["usage_incomplete"]
    assert row["grade"] is None and AVAILABLE not in row and trial.lifecycle[-1] == "reset"
    assert json.loads((batch.REPO / row["answer_file"]).read_bytes())[MODE] == route_prompt.MODE
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke("--retry-failed")
    assert len(trial.pilots) == 1


def test_staged_result_survives_interruption_without_repayment_or_mode_switch(trial, monkeypatch):
    publish = batch.Journal.publish

    def interrupt(journal, shard, *args):
        if (journal.directory / f"ready-{shard}.json").exists():
            raise RuntimeError("synthetic interruption")
        return publish(journal, shard, *args)

    with monkeypatch.context() as m:
        m.setattr(batch.Journal, "publish", interrupt)
        with pytest.raises(RuntimeError, match="interruption"):
            trial.invoke(FLAG, "--max-starts", "1")
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke()
    assert trial.invoke(FLAG) == 0
    assert json.loads((trial.out / "runs.jsonl").read_bytes())[AVAILABLE] is True
    monkeypatch.setattr(route_prompt, "MODE", "future-version")
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(FLAG, "--repeats", "2")
    assert len(trial.pilots) == len(trial.asks) == 1


def test_laptop_forwards_only_explicit_learning_switches_before_any_cluster_setup():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    for switch, flag in (("RouteCounts", FLAG), ("LogAssertions", "--log-assertions")):
        assert f"[switch]${switch}," in LAPTOP
        assert LAPTOP.index(f'throw "{switch}') < LAPTOP.index("Resolve-ClusterConfig")
        assert LAPTOP.count(flag) == 1
    if not shell:
        pytest.skip("no PowerShell interpreter")
    # Execute only pure parameter checks and argument construction. Do not
    # load the cluster helper, configuration, model launcher or native tools.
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
    $options = @{Action=$mode; Prompt='v4'; LogWindowMs=$true; SampleSummary=$true; LogFeedback=$true}
    $base = @(& $plan @options)
    if ($base -contains '--route-counts' -or $base -contains '--log-assertions') { throw 'default changed' }
    $both = @(& $plan @options -LogAssertions -RouteCounts)
    if (($both -join '|') -ne (($base -join '|') + '|--log-assertions|--route-counts')) { throw 'lost switch' }
    $only = @(& $plan @options -RouteCounts)
    if (($only -join '|') -ne (($base -join '|') + '|--route-counts')) { throw 'not independent' }
}
foreach ($invalid in @(@{Action='check'}, @{Action='batch';AcceptLegacy=$true}, @{Action='pilot';Prompt='v3'})) {
    try { & $plan @invalid -RouteCounts; throw 'unsafe combination accepted' }
    catch { if ($_.Exception.Message -notlike 'RouteCounts*') { throw } }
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
