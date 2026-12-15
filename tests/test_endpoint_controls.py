"""Offline checks of fixed synthetic controls. No jq installation, downloads or historical traces."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import endpoint_controls as controls


def _reply(rows):
    return SimpleNamespace(returncode=0, stdout=json.dumps(rows).encode(), stderr=b"")


def test_each_endpoint_is_checked_even_if_global_totals_and_port_values_match():
    slices, expected, _ = controls._fixtures()
    assert [item["addressType"] for item in slices["items"]] == ["IPv4", "IPv6"]
    rows = [{"k": key, **row} for key, row in expected.items()]
    assert {row["r"] for row in rows} == {True, False}
    assert controls._result(_reply(rows[::-1]), "joint", expected)["complete"] == 4
    rows[0]["p"], rows[2]["p"] = rows[2]["p"], rows[0]["p"]
    result = controls._result(_reply(rows), "joint", expected)
    assert result == {
        "outcome": "wrong_value",
        "rows": 4,
        "address_matches": 4,
        "port_matches": 2,
        "ready_matches": 4,
        "complete": 2,
    }
    rows[0]["r"] = 1  # A numeric one does not establish a JSON true.
    assert controls._result(_reply(rows), "joint", expected)["ready_matches"] == 3
    with pytest.raises(ValueError):
        controls._result(_reply(rows + rows[:1]), "joint", expected)


@pytest.mark.parametrize("group,missing", [("ports_plain", None), ("ports_optional", [])])
def test_returned_rows_can_all_be_missing_ports(group, missing):
    _, expected, _ = controls._fixtures()
    rows = [{"k": key, **values, "p": missing} for key, values in expected.items()]
    result = controls._result(_reply(rows), group, expected)
    assert result["outcome"] == "wrong_empty" and result["complete"] == result["port_matches"] == 0
    assert result["rows"] == result["ready_matches"] == result["address_matches"] == 4
    if group == "ports_plain":
        for row in rows:
            row["p"] = [{"port": port} for port in expected[row["k"]]["p"]]
        assert controls._result(_reply(rows), group, expected)["outcome"] == "correct"


def test_legacy_addresses_must_retain_the_ip_projection():
    _, expected, core = controls._fixtures()
    objects = core["subsets"][0]["addresses"]
    values = [row["ip"] for row in objects]
    assert controls._result(_reply(values), "core_v1", expected) == {"outcome": "correct", "values": 1}
    assert controls._result(_reply(objects), "core_v1", expected) == {"outcome": "wrong_value", "values": 1}


@pytest.mark.parametrize(
    "diagnostic,message",
    [("jq_index", 'Cannot index string with string "ip"'), ("jq_iterate", "Cannot iterate over null (null)")],
)
def test_require_actual_runtime_failure_without_other_output(diagnostic, message):
    error = f"jq: error (at <stdin>:1): {message}\r\n".encode()
    response = SimpleNamespace(returncode=5, stdout=b"", stderr=error)
    assert controls._result(response, "joint", {}) == {"outcome": "runtime_error", "diagnostic": diagnostic}
    for changes in ({"stdout": b"[]"}, {"returncode": 2}, {"stderr": error + b"unexpected"}):
        with pytest.raises(ValueError):
            controls._result(SimpleNamespace(**(vars(response) | changes)), "joint", {})


@pytest.mark.parametrize("host", ["win32", "linux", "unsupported"])
@pytest.mark.parametrize("size", [3, 1_026_560, 2_255_816])
def test_no_subprocess_for_wrong_platform_size_or_hash(tmp_path, monkeypatch, host, size):
    monkeypatch.setattr(controls, "sys", SimpleNamespace(platform=host))
    binary = tmp_path / "jq"
    binary.write_bytes(b"x" * size)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected invocation"))
    with pytest.raises(ValueError):
        controls.reproduce(binary)


@pytest.mark.parametrize("failure", ["version", "timeout"])
def test_isolated_fixed_command_and_no_publication_on_failure(tmp_path, monkeypatch, capsys, failure):
    source = tmp_path / "untrusted"
    dest = tmp_path / "report.json"
    calls = []
    name = "jq-linux-amd64" if sys.platform == "linux" else "jq-windows-amd64.exe"
    monkeypatch.setattr(controls, "_verified_bytes", lambda _: (name, b"synthetic-only"))

    def fake_run(cmd, *, cwd, env, input, capture_output, timeout, check, shell):
        exe = Path(cmd[0])
        assert exe.parent == Path(cwd) != source.parent and exe.name == name
        if sys.platform == "linux":
            assert exe.stat().st_mode & 0o777 == 0o700
        assert exe.read_bytes() == b"synthetic-only" and cmd[1:3] == ["-L", cwd]
        assert not shell and not check and capture_output and 0 < timeout <= 5
        assert env["HOME"] == env["USERPROFILE"] == cwd and "PATH" not in env
        calls.append(exe)
        if len(calls) == 1:
            assert cmd[3:] == ["--version"] and not input
            version = b"unknown" if failure == "version" else b"jq-1.8.1\r\n"
            return SimpleNamespace(returncode=0, stdout=version, stderr=b"")
        assert cmd[3:] == ["-c", "[.items[] | .endpoints[]?.addresses[]?.ip]"]
        assert json.loads(input) == controls._fixtures()[0]
        raise subprocess.TimeoutExpired("SYNTHETIC_PRIVATE", timeout)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(SystemExit) as exc:
        controls.main(["--jq", str(source), "--out", str(dest)])
    assert exc.value.code == 2 and not dest.exists()
    assert len(calls) == (1 if failure == "version" else 2)
    assert not calls[0].exists()
    output = capsys.readouterr()
    assert not output.out and "SYNTHETIC_PRIVATE" not in output.err


def test_existing_output_is_untouched(tmp_path, monkeypatch):
    dest = tmp_path / "report.json"
    dest.write_bytes(b"previous")
    monkeypatch.setattr(controls, "reproduce", lambda _: pytest.fail("must check destination first"))
    with pytest.raises(SystemExit):
        controls.main(["--jq", "ignored", "--out", str(dest)])
    assert dest.read_bytes() == b"previous"
