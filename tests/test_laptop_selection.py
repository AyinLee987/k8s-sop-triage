"""Check only the pre-setup guards and synthetic argument forwarding on the laptop launcher."""

import shutil
import subprocess

import pytest
from test_laptop_coach_v2 import _source


def test_selection_and_frame_checks_precede_setup():
    head, _ = _source().split("$runArgs = @()")
    assert "$PSBoundParameters.ContainsKey('Scenario')" in head
    assert "$PSBoundParameters.ContainsKey('Scenarios')" in head
    assert "$Frame -cnotin" in head


@pytest.mark.parametrize("shell", [exe for exe in ("powershell", "pwsh") if shutil.which(exe)])
def test_explicit_selection_cannot_fall_back_to_defaults_and_frame_is_forwarded_once(shell, tmp_path):
    # Reject new commands even inside the isolated blocks. Need is confined to alertbatch.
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

function Assert-SelectionRejected([hashtable]$Options, [string]$Message) {
    try { $null = & $guard @Options }
    catch {
        if ($_.Exception -is [System.Management.Automation.ParameterBindingException] -or
            $_.Exception.Message -notmatch $Message) { throw }
        return
    }
    throw "unexpected fallback for $($Options.Action) $Message"
}
Assert-SelectionRejected @{Action='batch'; Scenario='X'} 'Scenarios'
Assert-SelectionRejected @{Action='pilot'; Scenarios='X,Y'} 'Scenario'
foreach ($wrong in $null, '', '  ', ',', ' , ', 'X,,Y', 'X, ,Y', 'X,', ',X', 'X,X', 'X Y X') {
    Assert-SelectionRejected @{Action='batch'; Scenarios=$wrong} 'Scenarios'
    Assert-SelectionRejected @{Action='batch'; Scenarios=$wrong; Scenario='X'} 'Scenarios'
}
foreach ($wrong in $null, '', '  ', 'X,Y', 'X Y') {
    Assert-SelectionRejected @{Action='pilot'; Scenario=$wrong} 'Scenario'
    Assert-SelectionRejected @{Action='pilot'; Scenario=$wrong; Scenarios='X,Y'} 'Scenario'
}

if ((@(& $plan -Action batch) -join '|') -cne 'batch|--repeats|3') { throw 'batch default changed' }
if ((@(& $plan -Action pilot) -join '|') -cne 'pilot|R06') { throw 'pilot default changed' }
if ((@(& $plan -Action pilot -Scenario Y -Scenarios '') -join '|') -cne 'pilot|Y') { throw 'pilot ignored ID' }
if ((@(& $plan -Action batch -Scenario '' -Scenarios Y) -join '|') -cne 'batch|--repeats|3|--scenarios|Y') {
    throw 'batch ignored a single explicit ID'
}
foreach ($value in 'X,Y', 'X Y', 'X, Y') {
    $forward = @(& $plan -Action batch -Scenarios $value)
    if (($forward -join '|') -cne 'batch|--repeats|3|--scenarios|X,Y') { throw 'lost selection' }
}

foreach ($mode in 'pilot', 'batch', 'loop') {
    foreach ($bad in 'NONE', 'Prod', 'x', 'none ', ' ') {
        Assert-SelectionRejected @{Action=$mode; Frame=$bad} 'Frame'
    }
    $options = @{Action=$mode; Scenario='X'; Scenarios='Y,Z'; Tag='unit'; Metrics=$true}
    $normal = @(& $plan @options)
    if ($mode -eq 'pilot' -and ($normal -join '|') -cne 'pilot|X|--metrics') { throw 'pilot selected plural' }
    if ($mode -eq 'batch' -and ($normal -join '|') -cne 'batch|--repeats|3|--scenarios|Y,Z|--tag|unit|--metrics') {
        throw 'batch selected singular'
    }
    if ($normal -contains '--frame' -or (@(& $plan @options -Frame '') -join '|') -cne ($normal -join '|')) {
        throw 'changed default frame'
    }
    foreach ($frame in 'prod', 'none') {
        $argsList = @(& $plan @options -Frame $frame)
        $slot = [array]::IndexOf($argsList, '--frame')
        if ($slot -lt 0 -or $argsList[$slot+1] -cne $frame -or @($argsList -ceq '--frame').Count -ne 1) {
            throw 'missing, wrong or repeated frame'
        }
        if (($argsList -cne '--frame' -cne $frame -join '|') -cne ($normal -join '|')) {
            throw 'frame changed other arguments'
        }
    }
}
Write-Output 'ok'
"""
    result = subprocess.run(
        [shutil.which(shell), "-NoProfile", "-NonInteractive", "-Command", probe],
        cwd=tmp_path,
        input=_source(),
        capture_output=True,
        encoding="utf8",
        errors="replace",
        timeout=25,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr
