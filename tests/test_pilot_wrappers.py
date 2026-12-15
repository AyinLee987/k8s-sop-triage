"""Exercise only the shell drivers. No runner, scenarios or PowerShell files are in this sandbox."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def bash():
    if os.name != "nt":
        return shutil.which("bash")
    # Windows system32/bash.exe is a WSL launcher. Use a native Git Bash from this environment.
    git = shutil.which("git")
    if git:
        shell = Path(git).parents[1] / "bin/bash.exe"
        if shell.is_file():
            return str(shell)
    return None


@pytest.mark.parametrize(
    "name,total,log", [("stage6_run.sh", 20, "stage6.log"), ("v3_pilot_run.sh", 4, "v3-pilot.log")]
)
@pytest.mark.parametrize("fail_at", [0, 2])
def test_script_stops_on_runner_exit_even_when_filter_matches(tmp_path, name, total, log, fail_at):
    if not bash():
        pytest.skip("requires bash or Git Bash")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    driver = shutil.copy(Path(__file__).resolve().parents[1] / "scripts" / name, scripts)
    stub = tmp_path / "fake"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        "echo batch >> calls\n"
        'if [[ $(wc -l < calls) -eq $FAIL ]]; then echo "ERROR fake"; exit 7; fi\n'
        'echo "successful but unrelated output"\n',
        encoding="utf-8",
        newline="\n",
    )
    stub.chmod(0o700)
    env = {**os.environ, "PWSH": "./fake", "FAIL": str(fail_at)}
    result = subprocess.run([bash(), Path(driver).name], env=env, cwd=scripts, capture_output=True, timeout=60)
    assert (tmp_path / "calls").read_text().count("batch") == (fail_at or total)
    output = (tmp_path / ".local" / log).read_text(encoding="utf8")
    assert ("ALL DONE" in output) == (not fail_at)
    assert ("STOPPED" in output) == bool(fail_at)
    assert result.returncode == int(bool(fail_at))
