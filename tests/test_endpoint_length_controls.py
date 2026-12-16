"""Check fixed synthetic EndpointSlice counts without jq, external queries or saved records."""

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from scripts import endpoint_length_controls as experiment

# Hand-counted jq results. A tuple records array length, characters, UTF-8 bytes and slice port count.
_CASES = {
    "one_short": (1, 54, 54, 1),
    "one_long": (1, 107, 107, 1),
    "two_short": (2, 107, 107, 1),
    "one_unicode": (1, 54, 56, 1),
    "one_extra_port": (1, 54, 54, 2),
    "empty": (0, 2, 2, 1),
    "missing": (None, 4, 4, 1),
    "null": (None, 4, 4, 1),
    "object": (None, 2, 2, 1),
    "string": (None, 2, 2, 1),
    "number": (None, 1, 1, 1),
    "boolean": (None, 5, 5, 1),
}


def _rows():
    return [
        {
            "present": case != "missing",
            "endpoint_count": count,
            "tostring_chars": chars,
            "tostring_utf8_bytes": size,
            "ports": [8080, 9090][:ports],
        }
        for case, (count, chars, size, ports) in _CASES.items()
    ]


def test_collision_changes_only_endpoint_metadata_and_membership():
    items = experiment._fixtures()
    assert list(items) == list(_CASES)
    short = items["one_short"]
    member = short["endpoints"][0]
    assert items["one_long"] == short | {
        "endpoints": [member | {"targetRef": {"name": "a" * 54}}]
    }
    assert items["two_short"]["endpoints"][0] == member
    assert items["two_short"]["ports"] == items["one_long"]["ports"] == short["ports"]
    assert items["one_extra_port"]["endpoints"] == short["endpoints"]
    assert "endpoints" not in items["missing"]
    assert items["null"]["endpoints"] is None
    assert items["empty"]["endpoints"] == []
    assert [experiment._expected(item) for item in items.values()] == _rows()


def _stub(monkeypatch, rows, *, newline=b"\n", status=0, stderr=b""):
    @contextmanager
    def verified(_):
        def run(expression, payload):
            assert expression == experiment._QUERY
            assert "(.endpoints | tostring | length)" in expression
            assert (
                'if (.endpoints | type) == "array" then (.endpoints | length) else null end'
                in expression
            )
            assert json.loads(payload)["items"] == list(experiment._fixtures().values())
            return SimpleNamespace(
                returncode=status,
                stderr=stderr,
                stdout=json.dumps(rows).encode() + newline,
            )

        yield run

    monkeypatch.setattr(experiment.controls, "_verified_jq", verified)


@pytest.mark.parametrize("newline", [b"\r\n", b"\n"])
def test_cli_exposes_counts_only_and_preserves_unknowns(
    tmp_path, monkeypatch, capsys, newline
):
    _stub(monkeypatch, _rows(), newline=newline)
    out = tmp_path / "new.json"
    assert experiment.main(["--jq", "stub", "--out", str(out)]) == 0
    report = json.loads(out.read_bytes())
    assert set(report) == {"version", "jq_version", "summary", "counts"}
    assert report["version"] == 1 and report["jq_version"] == "jq-1.8.1"
    assert (
        json.loads(capsys.readouterr().out)
        == report["summary"]
        == {
            "synthetic_slices": 12,
            "arrays": 6,
            "unknown_counts": 6,
            "array_length_mismatches": 6,
        }
    )
    assert report["counts"] == {
        case: {
            "endpoint_count": count,
            "tostring_chars": chars,
            "tostring_utf8_bytes": size,
            "slice_port_count": ports,
        }
        for case, (count, chars, size, ports) in _CASES.items()
    }


@pytest.mark.parametrize(
    "case,field,value",
    [
        ("one_unicode", "tostring_chars", 56),
        ("one_short", "endpoint_count", True),
        ("two_short", "endpoint_count", 107),
        ("one_extra_port", "ports", [9090, 8080]),
        ("empty", "endpoint_count", False),
        ("missing", "present", True),
        ("null", "endpoint_count", 0),
        ("object", "endpoint_count", 0),
        ("one_short", "private", "SENTINEL"),
    ],
)
def test_unexpected_projection_is_never_published(
    tmp_path, monkeypatch, capsys, case, field, value
):
    rows = _rows()
    rows[list(_CASES).index(case)][field] = value
    _stub(monkeypatch, rows)
    out = tmp_path / "invalid.json"
    with pytest.raises(SystemExit) as exc:
        experiment.main(["--jq", "stub", "--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and "SENTINEL" not in captured.err


@pytest.mark.parametrize("status,stderr", [(5, b""), (0, b"SENTINEL")])
def test_process_errors_are_not_counts(monkeypatch, status, stderr):
    _stub(monkeypatch, _rows(), status=status, stderr=stderr)
    with pytest.raises(ValueError):
        experiment.reproduce("stub")


def test_no_input_or_query_options_and_no_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr(
        experiment, "reproduce", lambda _: pytest.fail("unexpected dispatch")
    )
    out = tmp_path / "new.json"
    args = ["--jq", "stub", "--out", str(out)]
    for flag in ("--source", "--expr", "--query", "--input"):
        with pytest.raises(SystemExit):
            experiment.main([*args, flag, "unexpected"])
    assert not out.exists()
    out.write_bytes(b"old")
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert out.read_bytes() == b"old"
