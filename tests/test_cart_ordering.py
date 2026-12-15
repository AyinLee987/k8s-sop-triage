"""The CI checks exercise the boundary without requiring a .NET install or package downloads."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from experiments.business import cart_ordering as experiment


def result():
    counts = {
        "add_miss": (1, 1),
        "get": (1, 0),
        "add_hit": (1, 1),
        "get_merged": (1, 0),
        "read_failure": (1, 0),
        "write_failure": (1, 1),
        "get_after_failures": (1, 0),
        "empty": (0, 1),
        "get_empty": (1, 0),
    }
    return {
        "calls": {name: {"reads": r, "writes": w} for name, (r, w) in counts.items()},
        "checks": {
            "read_before_write": True,
            "wait_for_write": True,
            "quantity_merged": True,
            "failures_propagated": True,
            "empty_value_read": True,
        },
    }


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data["calls"]["add_hit"].update(writes=0),
        lambda data: data["calls"]["read_failure"].update(writes=1),
        lambda data: data["calls"]["empty"].update(reads=False),
        lambda data: data["calls"]["get"].update(reads=1.0),
        lambda data: data["calls"]["add_miss"].update(key="private"),
        lambda data: data["calls"].pop("get_after_failures"),
        lambda data: data["checks"].update(read_before_write=1),
        lambda data: data["checks"].update(wait_for_write=False),
        lambda data: data["checks"].pop("empty_value_read"),
        lambda data: data.update(logs="private"),
    ],
)
def test_inconsistent_counts_or_unknown_data_do_not_pass(change):
    data = result()
    change(data)
    with pytest.raises(ValueError):
        experiment._validated(json.dumps(data).encode())


@pytest.mark.parametrize("raw", [b"", b"[]", b'{"checks":{},"checks":{}}', b'{"calls":NaN}'])
def test_invalid_output_is_not_a_report(raw):
    with pytest.raises(ValueError):
        experiment._validated(raw)


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / "src/cartservice/src/Program.cs"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"original")
    monkeypatch.setattr(
        experiment.upstream, "LOCK", {"src/cartservice/src/Program.cs": hashlib.sha256(b"original").hexdigest()}
    )
    monkeypatch.setattr(experiment.upstream, "urlopen", lambda *a, **kw: pytest.fail("unexpected fetch"))
    return tmp_path


def test_only_isolated_entry_point_runs_and_only_counts_are_printed(source, monkeypatch, capsys):
    monkeypatch.setenv("CART_TEST_UNRELATED", "not inherited")
    calls = []

    def run(command, *, cwd, env, stdin, stdout, stderr, timeout, check):
        assert check is False
        calls.append(tuple(command))
        assert cwd != source / experiment.upstream.CART
        assert (cwd / "Program.cs").read_bytes() == (
            experiment.upstream.HERE / "overlay/CartOrdering.cs"
        ).read_bytes()
        assert env["NuGetAudit"] == "false" and env["DOTNET_CLI_TELEMETRY_OPTOUT"] == "1"
        assert env["DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE"] == "true"
        assert "<packageSources><clear /></packageSources>" in Path(env["RestoreConfigFile"]).read_text()
        assert "CART_TEST_UNRELATED" not in env
        assert timeout > 0 and stdin == stderr == subprocess.DEVNULL and stdout == subprocess.PIPE
        output = b"private build output" if len(calls) == 1 else json.dumps(result()).encode()
        return subprocess.CompletedProcess(command, 0, output)

    monkeypatch.setattr(experiment.subprocess, "run", run)
    experiment.main(["--source", str(source)])
    assert json.loads(capsys.readouterr().out) == result()
    assert len(calls) == 2 and calls[0][:2] == ("dotnet", "build")
    assert calls[1] == ("dotnet", calls[0][-1] / "cartservice.dll")
    assert not calls[0][-1].parent.exists()
    assert (source / experiment.upstream.CART / "Program.cs").read_bytes() == b"original"


def test_unverified_source_stops_before_build(source, monkeypatch):
    (source / experiment.upstream.CART / "Program.cs").write_bytes(b"changed")
    monkeypatch.setattr(experiment.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected build"))
    with pytest.raises(ValueError, match="SHA-256"):
        experiment.verify(source)


@pytest.mark.parametrize("bad_step", [1, 2])
def test_failure_is_not_reported_as_a_pass(source, monkeypatch, capsys, bad_step):
    count = 0

    def failed(command, **kwargs):
        nonlocal count
        count += 1
        return subprocess.CompletedProcess(command, int(count == bad_step), b"private-output")

    monkeypatch.setattr(experiment.subprocess, "run", failed)
    with pytest.raises(SystemExit) as exc:
        experiment.main(["--source", str(source)])
    assert exc.value.code != 0 and count == bad_step
    captured = capsys.readouterr()
    assert not captured.out and "private-output" not in captured.err
