"""Exercise only the isolated argument blocks. Never source the launcher or its configuration."""

import re
import shutil
import subprocess

import pytest
from test_laptop_samples import LAPTOP


def test_endpoint_feedback_is_opt_in_and_checked_before_setup():
    head = LAPTOP[: LAPTOP.index("$Repo =")]
    assert "[switch]$EndpointFeedback," in head
    assert (
        "$EndpointFeedback -and ($Action -notin @('pilot', 'batch') -or $AcceptLegacy -or $LogFeedback)" in head
    )
    assert "$EndpointFeedback -and $Prompt -cnotin @('', 'auto', 'v4')" in head
    assert LAPTOP.count("--endpoint-feedback") == 1
    assert "if ($EndpointFeedback) { $runArgs += '--endpoint-feedback' }" in LAPTOP


@pytest.mark.parametrize("shell", [cmd for cmd in ("pwsh", "powershell") if shutil.which(cmd)])
def test_only_valid_endpoint_options_are_forwarded(shell, tmp_path):
    head = LAPTOP[LAPTOP.index("[CmdletBinding()]") : LAPTOP.index("$Repo =")]
    args = LAPTOP[LAPTOP.index("$runArgs = @()") : LAPTOP.index("$tty =")]
    source = "\n".join(line for line in (head + args).splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"(?i)\b(?:docker|kubectl|python|Resolve-ClusterConfig)\b|[&\x60]|\$env:", source)
    script = r"""
$ErrorActionPreference = 'Stop'
$source = [Console]::In.ReadToEnd()
$tokens = $errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'bad parameter or forwarding syntax' }
foreach ($cmd in $tree.FindAll({param($n) $n -is [System.Management.Automation.Language.CommandAst]}, $true)) {
    if ($cmd.GetCommandName() -ne 'Need') { throw 'unexpected command' }
}
$plan = [scriptblock]::Create($source + [Environment]::NewLine + '$runArgs')
foreach ($mode in 'pilot','batch') {
    foreach ($prompt in '', 'auto', 'v4') {
        foreach ($extras in @(@{}, @{RouteCounts=$true}, @{SlowCheckoutCount=$true})) {
            $options = @{Action=$mode; Prompt=$prompt; Tag='unit'; Scenario='X'; Scenarios='X,Y'}
            if ($extras.Count) {
                $options += @{LogAssertions=$true; LogWindowMs=$true; Metrics=$true; SampleSummary=$true}
                $options += $extras
            }
            $base = @(& $plan @options)
            if ($base[0] -ne $mode -or $base -contains '--endpoint-feedback') { throw 'unexpected default' }
            $enabled = @(& $plan @options -EndpointFeedback)
            if (($enabled -join '|') -ne (($base -join '|') + '|--endpoint-feedback')) {
                throw 'lost or duplicate flag'
            }
            if ($extras.Count -and ($enabled -notcontains '--log-window-ms' -or
                $enabled -notcontains '--metrics' -or $enabled -notcontains '--sample-dir' -or
                $enabled -notcontains '--log-assertions')) { throw 'missing companion switch' }
        }
    }
    foreach ($invalid in @(@{LogFeedback=$true}, @{AcceptLegacy=$true},
                          @{Prompt='v2'}, @{Prompt='v3'}, @{Prompt='V4'})) {
        try { & $plan -Action $mode -Tag unit -EndpointFeedback @invalid; throw 'accepted bad flags' }
        catch { if ($_.Exception.Message -notlike 'EndpointFeedback*') { throw } }
    }
}
foreach ($mode in 'check','loop','fix','metrics','validate','alertbatch','noise','shell','sweep','admission','anchoring') {
    try { & $plan -Action $mode -EndpointFeedback; throw 'accepted unsupported action' }
    catch { if ($_.Exception.Message -notlike 'EndpointFeedback*') { throw } }
}
Write-Output 'ok'
"""
    result = subprocess.run(
        [shutil.which(shell), "-NoProfile", "-NonInteractive", "-Command", script],
        cwd=tmp_path,
        input=source,
        capture_output=True,
        encoding="utf8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr
