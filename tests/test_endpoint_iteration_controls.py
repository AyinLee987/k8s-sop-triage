"""Synthetic null-iteration controls without jq installation, cluster data or archived queries."""

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from scripts import endpoint_iteration_controls as experiment

_ERROR = b"jq: error (at <stdin>:1): Cannot iterate over null (null)"
_ARMS = ("nested", "slice_only", "slice_guarded")


@pytest.mark.parametrize(
    "case,required,default",
    [
        ("items_empty", ("no_slices",) * 3, ("no_slices",) * 3),
        ("endpoints_empty", ("no_endpoints",) * 3, ("no_endpoints",) * 3),
        ("endpoints_missing", ("jq_iterate",) * 3, ("no_endpoints",) * 3),
        ("endpoints_null", ("jq_iterate",) * 3, ("no_endpoints",) * 3),
        ("addresses_missing", ("jq_iterate",) * 3, ("null_addresses",) * 3),
        ("addresses_null", ("jq_iterate",) * 3, ("null_addresses",) * 3),
        ("all_paths_present", ("values",) * 3, ("values",) * 3),
        ("ports_at_slice", ("jq_iterate", "values", "values"), None),
        ("ports_missing", ("jq_iterate", "jq_iterate", "null_ports"), None),
        ("ports_null", ("jq_iterate", "jq_iterate", "null_ports"), None),
        ("ports_empty", ("jq_iterate", "empty_ports", "empty_ports"), None),
        ("distinct_slices", ("jq_iterate", "values", "values"), None),
    ],
)
def test_same_diagnostic_different_sources_and_repairs(case, required, default):
    items = experiment._fixtures()[case]
    for template, expected in (
        ("required", required),
        ("default_endpoints", default or required),
    ):
        for arm, target in zip(_ARMS, expected, strict=True):
            outcome, rows = experiment._expected(items, template, arm)
            assert outcome == target
            assert (rows is None) == (target == "jq_iterate")
            if target == "no_slices":
                assert rows == []
            if target == "no_endpoints":
                assert rows == [{"e": []}]
            if target == "null_addresses":
                assert rows == [{"e": [{"a": None, "p": [8080, 9090]}]}]
            if target in ("null_ports", "empty_ports"):
                assert rows[0]["e"][0]["p"] == (None if target == "null_ports" else [])


def test_address_controls_isolate_the_missing_iterator_and_only_port_scope_changes():
    cases = experiment._fixtures()
    for name in ("addresses_null", "addresses_missing"):
        (item,) = cases[name]
        assert item["endpoints"][0]["ports"] == item["ports"] and item["ports"]
    (item,) = cases["ports_at_slice"]
    assert item["endpoints"][0]["addresses"] and "ports" not in item["endpoints"][0]
    assert (
        "ports" not in cases["ports_missing"][0]
        and cases["ports_null"][0]["ports"] is None
    )
    for template, arms in experiment._QUERIES.items():
        original = arms["nested"]
        assert (".endpoints[]" in original) == (template == "required")
        assert ("[.addresses[]]" in original) == (template == "required")
        if template == "default_endpoints":
            assert "(.endpoints // [])[]" in original and "a:.addresses" in original
        bound = original.replace(".items[] | ", ".items[] | . as $slice | ")
        assert arms["slice_only"] == bound.replace(".ports[]", "$slice.ports[]")
        assert arms["slice_guarded"] == arms["slice_only"].replace(
            "[$slice.ports[] | .port]",
            "(if $slice.ports == null then null else [$slice.ports[] | .port] end)",
        )


def _reply(rows, newline=b"\n"):
    if rows is None:
        return SimpleNamespace(returncode=5, stderr=_ERROR + newline, stdout=b"")
    body = b"".join(json.dumps(row).encode() + newline for row in rows)
    return SimpleNamespace(returncode=0, stderr=b"", stdout=body)


def test_do_not_accept_ports_from_a_different_slice_even_when_number_of_endpoints_matches():
    items = experiment._fixtures()["distinct_slices"]
    _, expected = experiment._expected(items, "required", "slice_guarded")
    rows = json.loads(json.dumps(expected))
    assert [r["p"] for r in rows[0]["e"]] == [[8080, 9090]] * 2
    assert [r["p"] for r in rows[1]["e"]] == [[8443]] * 2
    left, right = rows[0]["e"][0], rows[1]["e"][0]
    left["p"], right["p"] = right["p"], left["p"]
    with pytest.raises(ValueError):
        experiment._verify(_reply(rows), expected)


@pytest.mark.parametrize(
    "change",
    [
        {"stdout": b'{"e":[]}\n'},
        {"returncode": 1},
        {"stderr": _ERROR + b"\nSENTINEL"},
        {
            "stderr": _ERROR.replace(
                b"iterate over null (null)", b'index string with string "ip"'
            )
        },
    ],
)
def test_error_with_other_diagnostics_or_partial_output_does_not_count(change):
    result = _reply(None)
    vars(result).update(change)
    with pytest.raises(ValueError):
        experiment._verify(result, None)


def _fake_jq(monkeypatch, newline, *, change_line=False):
    @contextmanager
    def verified(_):
        calls = []
        expressions = {
            expr: (template, arm)
            for template, arms in experiment._QUERIES.items()
            for arm, expr in arms.items()
        }

        def run(expression, payload):
            items = json.loads(payload)["items"]
            assert items in experiment._fixtures().values()
            template, arm = expressions[expression]
            _, rows = experiment._expected(items, template, arm)
            process = _reply(rows, newline)
            if change_line and template == "required":
                process.stderr = process.stderr.replace(b"<stdin>:1", b"<stdin>:2")
            calls.append((payload, expression))
            return process

        yield run
        assert len(set(calls)) == len(calls) == 72

    monkeypatch.setattr(experiment.controls, "_verified_jq", verified)


def test_stable_counts_only_across_platform_line_endings(tmp_path, monkeypatch, capsys):
    outputs = []
    for i, newline in enumerate((b"\r\n", b"\n")):
        _fake_jq(monkeypatch, newline)
        out = tmp_path / f"report-{i}.json"
        assert experiment.main(["--jq", "stub", "--out", str(out)]) == 0
        outputs.append(out.read_bytes())
        report = json.loads(outputs[-1])
        assert (
            report["summary"]
            == json.loads(capsys.readouterr().out)
            == {
                "cases": 12,
                "queries": 72,
                "distinct_null_diagnostics": 1,
                "null_iterations": {
                    "required": {"nested": 9, "slice_only": 6, "slice_guarded": 4},
                    "default_endpoints": {
                        "nested": 5,
                        "slice_only": 2,
                        "slice_guarded": 0,
                    },
                },
            }
        )
        assert (
            report["outcomes"]["required"]["addresses_null"]["slice_guarded"]
            == "jq_iterate"
        )
        assert (
            report["outcomes"]["default_endpoints"]["addresses_null"]["slice_guarded"]
            == "null_addresses"
        )
    assert outputs[0] == outputs[1] and b"\r" not in outputs[0]
    for value in (
        b"192.0.2.",
        b"2001:db8",
        b"8080",
        b"8443",
        b".items",
        b"stdin",
        b"targetRef",
    ):
        assert value not in outputs[0]


def test_different_diagnostics_stop_publication(tmp_path, monkeypatch, capsys):
    _fake_jq(monkeypatch, b"\n", change_line=True)
    out = tmp_path / "unexpected.json"
    with pytest.raises(SystemExit) as exc:
        experiment.main(["--jq", "stub", "--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
    output = capsys.readouterr()
    assert not output.out and "stdin" not in output.err


def test_no_external_input_expression_or_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr(
        experiment, "reproduce", lambda _: pytest.fail("unexpected dispatch")
    )
    out = tmp_path / "new.json"
    args = ["--jq", "stub", "--out", str(out)]
    for flag in ("--source", "--query", "--expr", "--input"):
        with pytest.raises(SystemExit):
            experiment.main([*args, flag, "unexpected"])
    out.write_bytes(b"previous")
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert out.read_bytes() == b"previous"
