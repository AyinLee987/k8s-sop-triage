"""Check the synthetic rewrite experiment without an installed jq interpreter."""

import json
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import endpoint_repair_controls as experiment


def test_template_matrix_uses_the_real_rewriter_and_keeps_label_literals():
    cases = list(experiment._templates())
    assert len({case.text for case in cases}) == len(cases) == 28
    for case in cases:
        result = experiment.endpoint_repair._rewrite(case.text)
        if not case.bad_address and case.ports == "parent":
            assert result is None
        else:
            assert result and result != case.text
            assert result.startswith(case.text.partition("{")[0])
            assert "listed:.ports" in result


@pytest.mark.parametrize("mode", ["plain", "numbers", "fields"])
@pytest.mark.parametrize("reverse", [False, True])
def test_distinct_slice_ports_and_the_three_absent_or_empty_inputs(mode, reverse):
    data = experiment._fixture(reverse)
    items = {item["metadata"]["name"]: item for item in data["items"]}
    assert "ports" not in items["absent"]
    assert items["null"]["ports"] is None and items["empty"]["ports"] == []
    case = next(c for c in experiment._templates() if c.ports == mode and c.wrapped)
    (rows,) = experiment._expected(data, case)
    order = ["first", "second", "absent", "null", "empty"]
    assert [r["owner"] for r in rows] == (order[::-1] if reverse else order)
    members = {r["owner"]: r["members"] for r in rows}
    assert [m["active"] for m in members["first"]] == [not reverse, reverse]
    assert [m["active"] for m in members["second"]] == [reverse, not reverse]
    assert members["absent"][0]["listener"] is members["null"][0]["listener"] is None
    assert members["empty"][0]["listener"] == []
    for name, values in (("first", [8080, 9090]), ("second", [8443])):
        for member in members[name]:
            ports = member["listener"]
            numbers = ports if mode == "numbers" else [p["port"] for p in ports]
            assert numbers == (values[::-1] if reverse else values)


@pytest.mark.parametrize(
    "change",
    ["enclosure", "order", "member_order", "keys", "boolean", "empty", "alias", "port_scope", "cut", "extra"],
)
def test_recursive_comparison_rejects_broken_edits_at_each_level(change):
    case = next(c for c in experiment._templates() if not c.wrapped and c.ports == "fields")
    expected = experiment._expected(experiment._fixture(False), case)
    changed = deepcopy(expected)
    member = changed[0]["members"][0]
    if change == "enclosure":
        changed = [changed]
    elif change == "order":
        changed.reverse()
    elif change == "member_order":
        changed[0]["members"].reverse()
    elif change == "keys":
        member["listener"][0] = dict(reversed(list(member["listener"][0].items())))
    elif change == "boolean":
        member["active"] = 1
    elif change == "empty":
        changed[-1]["members"][0]["listener"] = None
    elif change == "alias":
        member["address"] = member.pop("ips")
    elif change == "port_scope":
        member["listener"] = changed[1]["members"][0]["listener"]
    elif change == "cut":
        changed.pop()
    else:
        changed.append(deepcopy(changed[-1]))
    with pytest.raises(ValueError):
        experiment._verify(changed, expected)


def test_real_cli_cancels_publication_when_candidate_outputs_incorrect_data(tmp_path, monkeypatch, capsys):
    calls = []

    @contextmanager
    def stub(_):
        def run(expression, payload):
            assert json.loads(payload) == experiment._fixture(False)
            calls.append(expression)
            if len(calls) == 1:
                error = b'jq: error (at <stdin>:1): Cannot index string with string "ip"\n'
                return SimpleNamespace(returncode=5, stdout=b"", stderr=error)
            return SimpleNamespace(returncode=0, stdout=b'{"private":"SENTINEL"}\n', stderr=b"")

        yield run

    monkeypatch.setattr(experiment.controls, "_verified_jq", stub)
    out = tmp_path / "no.json"
    with pytest.raises(SystemExit) as failure:
        experiment.main(["--jq", "stub", "--out", str(out)])
    assert failure.value.code == 2 and not out.exists() and len(calls) == 2
    assert calls[1] == experiment.endpoint_repair._rewrite(calls[0])
    captured = capsys.readouterr()
    assert not captured.out and all(value not in captured.err for value in ("SENTINEL", ".items", "192.0.2."))


def test_no_query_or_input_option_and_no_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr(experiment, "reproduce", lambda _: pytest.fail("unexpected dispatch"))
    out = tmp_path / "new.json"
    args = ["--jq", "stub", "--out", str(out)]
    for flag in ("--source", "--expr"):
        with pytest.raises(SystemExit):
            experiment.main([*args, flag, "unexpected"])
    assert not out.exists()
    out.write_bytes(b"old")
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert out.read_bytes() == b"old"
