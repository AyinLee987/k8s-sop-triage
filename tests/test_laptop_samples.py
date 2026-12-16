"""Inspect the mount and exercise only the pure parameter/argument blocks of Run-Laptop.ps1."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
LAPTOP = (SCRIPTS / "Run-Laptop.ps1").read_text(encoding="utf8")
ENTRY = (SCRIPTS / "laptop_entry.sh").read_text(encoding="utf8")
DEST = "/work/.local/holmes-samples"


def test_sample_destination_is_on_the_existing_writable_host_mount():
    mounts = LAPTOP[LAPTOP.index("$mounts =") :]
    assert """$mounts = @('-v', "${Repo}:/work")""" in mounts
    assert mounts.count(":/work") == 1 and "--tmpfs" not in mounts
    assert "--network kind @mounts" in mounts and "$Image @runArgs" in mounts
    assert "[switch]$SampleSummary" in LAPTOP
    assert LAPTOP.index('throw "SampleSummary') < LAPTOP.index("Resolve-ClusterConfig")
    assert LAPTOP.count("--sample-dir") == 1
    assert f"if ($SampleSummary) {{ $runArgs += @('--sample-dir', '{DEST}') }}" in LAPTOP
    for mode in ("pilot", "batch"):
        assert re.search(rf'(?m)^  {mode}\).*python scripts/holmes_{mode}\.py "\$@" ;;$', ENTRY)


def test_log_feedback_is_opt_in_and_guarded_before_cluster_setup():
    assert "[switch]$LogFeedback," in LAPTOP
    assert LAPTOP.index('throw "LogFeedback') < LAPTOP.index("Resolve-ClusterConfig")
    assert LAPTOP.count("--log-feedback") == 1
    assert "if ($LogFeedback) { $runArgs += '--log-feedback' }" in LAPTOP


def test_cart_feedback_guard_precedes_cluster_setup():
    assert "[switch]$CartFeedback," in LAPTOP
    assert LAPTOP.index('throw "CartFeedback') < LAPTOP.index("Resolve-ClusterConfig")
    assert LAPTOP.count("--cart-feedback") == 1


def test_only_synthetic_dispatch_with_no_cluster_setup_or_native_commands():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("no local PowerShell interpreter")
    # No dot-sourcing. Stop before locating the repo or reading settings and
    # resume only for argument construction, before the first container check.
    head = LAPTOP[LAPTOP.index("[CmdletBinding()]") : LAPTOP.index("$Repo =")]
    args = LAPTOP[LAPTOP.index("$runArgs = @()") : LAPTOP.index("$tty =")]
    probe = "\n".join(line for line in (head + args).splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(
        r"(?i)\b(?:docker|kubectl|python|Resolve-ClusterConfig)\b|[&\x60]|\$env:", probe
    )
    # Refuse to execute even these fragments if a future edit adds commands.
    # The existing Need call is confined to alertbatch, rejected by the early guard.
    script = r"""
$ErrorActionPreference = 'Stop'
$source = [Console]::In.ReadToEnd()
$tokens = $errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'bad parameter or forwarding syntax' }
$commands = $tree.FindAll({param($node) $node -is [System.Management.Automation.Language.CommandAst]}, $true)
foreach ($command in $commands) {
    if ($command.GetCommandName() -ne 'Need') { throw 'unexpected command' }
}
$plan = [scriptblock]::Create($source + [Environment]::NewLine + '$runArgs')
foreach ($mode in 'pilot', 'batch') {
    $base = @(& $plan -Action $mode -Scenario X -Scenarios 'X,Y' -Tag unit -Metrics -LogWindowMs)
    $extra = @(& $plan -Action $mode -Scenario X -Scenarios 'X,Y' -Tag unit -Metrics -LogWindowMs -SampleSummary)
    if ($base[0] -ne $mode -or $base -contains '--sample-dir') { throw 'unexpected default' }
    if ($base -notcontains '--metrics' -or $base -notcontains '--log-window-ms') { throw 'lost prior option' }
    if (($extra -join '|') -ne (($base -join '|') + '|--sample-dir|/work/.local/holmes-samples')) {
        throw 'wrong sample forwarding'
    }
    foreach ($window in $false, $true) {
        foreach ($sample in $false, $true) {
            $options = @{ Action=$mode; Scenario='X'; Scenarios='X,Y'; Tag='unit'; Metrics=$true;
                          LogWindowMs=$window; SampleSummary=$sample }
            $normal = @(& $plan @options)
            $feedback = @(& $plan @options -LogFeedback)
            if ($normal -contains '--log-feedback' -or ($normal -contains '--log-window-ms') -ne $window -or
                ($normal -contains '--sample-dir') -ne $sample) { throw 'unexpected defaults' }
            if (($feedback -join '|') -ne (($normal -join '|') + '|--log-feedback')) {
                throw 'wrong feedback forwarding'
            }
        }
    }
    foreach ($prompt in '', 'auto', 'v4') {
        foreach ($window in $false, $true) {
            $options = @{ Action=$mode; Scenario='X'; Scenarios='X,Y'; Tag='unit'; Prompt=$prompt;
                          LogWindowMs=$window; SampleSummary=$true }
            $normal = @(& $plan @options)
            $coach = @(& $plan @options -CoachFeedback)
            if ($normal -contains '--coach-feedback' -or ($coach -join '|') -ne (($normal -join '|') + '|--coach-feedback')) {
                throw 'wrong coach forwarding'
            }
            $cart = @(& $plan @options -CartFeedback)
            if ($normal -contains '--cart-feedback' -or ($cart -join '|') -ne (($normal -join '|') + '|--cart-feedback')) {
                throw 'wrong cart forwarding'
            }
        }
    }
    foreach ($conflict in 'AcceptLegacy', 'LogFeedback', 'EndpointFeedback', 'CartFeedback') {
        $extra = @{ $conflict=$true }
        try { & $plan -Action $mode -Tag unit @extra -CoachFeedback; throw 'accepted conflicting option' }
        catch { if ($_.Exception.Message -notlike 'CoachFeedback requires pilot or batch without*') { throw } }
    }
    foreach ($conflict in 'AcceptLegacy', 'LogFeedback', 'EndpointFeedback') {
        $extra = @{ $conflict=$true }
        try { & $plan -Action $mode -Tag unit @extra -CartFeedback; throw 'accepted conflicting option' }
        catch { if ($_.Exception.Message -notlike 'CartFeedback requires pilot or batch without*') { throw } }
    }
    foreach ($prompt in 'v2', 'v3', 'V4') {
        try { & $plan -Action $mode -Tag unit -Prompt $prompt -CoachFeedback; throw 'accepted prompt' }
        catch { if ($_.Exception.Message -ne 'CoachFeedback requires the auto or v4 prompt') { throw } }
        try { & $plan -Action $mode -Tag unit -Prompt $prompt -CartFeedback; throw 'accepted prompt' }
        catch { if ($_.Exception.Message -ne 'CartFeedback requires the auto or v4 prompt') { throw } }
    }
    try { & $plan -Action $mode -Tag unit -AcceptLegacy -LogFeedback; throw 'accepted legacy feedback' }
    catch { if ($_.Exception.Message -ne 'LogFeedback requires pilot or batch without AcceptLegacy') { throw } }
}
foreach ($mode in 'check','loop','fix','metrics','validate','alertbatch','noise','shell','sweep','admission','anchoring') {
    try { & $plan -Action $mode -SampleSummary; throw 'accepted unsupported mode' }
    catch { if ($_.Exception.Message -ne 'SampleSummary requires pilot or batch') { throw } }
    try { & $plan -Action $mode -CoachFeedback; throw 'accepted unsupported coach mode' }
    catch { if ($_.Exception.Message -notlike 'CoachFeedback requires pilot or batch without*') { throw } }
    try { & $plan -Action $mode -CartFeedback; throw 'accepted unsupported cart mode' }
    catch { if ($_.Exception.Message -notlike 'CartFeedback requires pilot or batch without*') { throw } }
    try { & $plan -Action $mode -LogFeedback; throw 'accepted unsupported feedback mode' }
    catch { if ($_.Exception.Message -ne 'LogFeedback requires pilot or batch without AcceptLegacy') { throw } }
}
Write-Output 'ok'
"""
    outcome = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", script],
        input=probe,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert outcome.returncode == 0 and outcome.stdout.strip() == "ok", outcome.stderr
