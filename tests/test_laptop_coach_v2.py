"""Exercise only the isolated PowerShell guards and argument construction, with synthetic options."""

import re
import shutil
import subprocess

import pytest
from test_laptop_samples import LAPTOP


def _source():
    header = LAPTOP[LAPTOP.index("[CmdletBinding()]") : LAPTOP.index("$Repo =")]
    forwarding = LAPTOP[LAPTOP.index("$runArgs = @()") : LAPTOP.index("$tty =")]
    script = "\n".join(line for line in (header + forwarding).splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"(?i)\b(?:docker|kubectl|python|Resolve-ClusterConfig)\b|[&\x60]|\$env:", script)
    return script


def test_v2_is_declared_before_setup_and_has_one_distinct_forwarding_site():
    header, forwarding = _source().split("$runArgs = @()")
    assert "[switch]$CoachFeedbackV2," in header
    assert "$CoachFeedbackV2" in header.partition("$ErrorActionPreference")[2]
    assert forwarding.count("'--coach-feedback-v2'") == 1
    assert forwarding.count("'--coach-feedback'") == 1


@pytest.mark.parametrize("shell", [exe for exe in ("pwsh", "powershell") if shutil.which(exe)])
def test_v2_switch_and_conflicts_in_the_real_argument_blocks_only(shell, tmp_path):
    # Match the existing laptop tests' AST allowlist. The lone Need invocation belongs to
    # alertbatch, which is never run. Invalid options see the pre-setup fragment alone.
    probe = r"""
$ErrorActionPreference = 'Stop'
$source = [Console]::In.ReadToEnd()
$tokens = $errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'invalid PowerShell fragment' }
foreach ($cmd in $tree.FindAll({param($n) $n -is [System.Management.Automation.Language.CommandAst]}, $true)) {
    if ($cmd.GetCommandName() -ne 'Need') { throw 'unexpected command in isolated fragment' }
}
$guard = [scriptblock]::Create($source.Substring(0, $source.IndexOf('$runArgs = @()')))
$plan = [scriptblock]::Create($source + [Environment]::NewLine + '$runArgs')

function Assert-CoachGuard([hashtable]$Options) {
    try { $null = & $guard @Options -CoachFeedbackV2 }
    catch {
        if ($_.Exception -is [System.Management.Automation.ParameterBindingException] -or
            $_.Exception.Message -notmatch 'CoachFeedback') { throw }
        return
    }
    throw 'invalid coach options reached setup'
}

$versions = @{CoachFeedback='--coach-feedback'; CoachFeedbackV2='--coach-feedback-v2';
              CartFeedback='--cart-feedback'; LogFeedback='--log-feedback'; EndpointFeedback='--endpoint-feedback'}
foreach ($mode in 'pilot','batch') {
    foreach ($prompt in '', 'auto', 'v4') {
        foreach ($extra in @(@{}, @{RouteCounts=$true}, @{SlowCheckoutCount=$true})) {
            $options = @{Action=$mode; Tag='unit'; Scenario='X'; Scenarios='X,Y'; Prompt=$prompt}
            if ($extra.Count) {
                $options += @{Metrics=$true; SampleSummary=$true; LogWindowMs=$true; LogAssertions=$true}
                $options += $extra
            }
            $plain = @(& $plan @options)
            $disabled = @(& $plan @options -CoachFeedbackV2:$false)
            if ($plain[0] -cne $mode -or ($plain -join '|') -cne ($disabled -join '|')) {
                throw 'v2 changed the default argument list'
            }
            foreach ($name in $versions.Keys) {
                $option = @{$name=$true}
                $flag = $versions[$name]
                $forwarded = @(& $plan @options @option)
                if ($plain -ccontains $flag -or @($forwarded -ceq $flag).Count -ne 1 -or
                    (($forwarded -cne $flag) -join '|') -cne ($plain -join '|')) {
                    throw "unexpected forwarding for $name"
                }
            }
        }
    }
    foreach ($conflict in 'AcceptLegacy','CoachFeedback','LogFeedback','EndpointFeedback','CartFeedback') {
        Assert-CoachGuard @{Action=$mode; Tag='unit'; $conflict=$true}
    }
    foreach ($bad in 'v2','v3','V4','AUTO','v4 ','unknown') {
        Assert-CoachGuard @{Action=$mode; Prompt=$bad; Tag='unit'}
    }
}
foreach ($mode in 'check','loop','fix','metrics','validate','alertbatch','noise','shell','sweep','admission','anchoring') {
    Assert-CoachGuard @{Action=$mode; Tag='unit'}
}
Write-Output 'ok'
"""
    result = subprocess.run(
        [shutil.which(shell), "-NoProfile", "-NonInteractive", "-Command", probe],
        cwd=tmp_path,
        input=_source(),
        capture_output=True,
        encoding="utf8",
        timeout=20,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr
