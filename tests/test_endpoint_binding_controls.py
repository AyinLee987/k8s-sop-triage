"""Synthetic EndpointSlice binding checks through the in-memory dispatcher. Never execute jq."""

import json
from collections import Counter
from types import SimpleNamespace

import pytest
from test_endpoint_dispatch_repro import _api, _out

from scripts import endpoint_repair_controls as fixtures

_ORIGINALS = {
    case.text: case
    for case in fixtures._templates()
    if case.ports != "parent" and (case.bad_address or case.ports == "fields")
}


def _fixed(case):
    """The three known listener projections are independent of the production rewrite logic."""
    text = case.text.replace("{owner:", ". as $slice | {owner:").replace(".ip]", "]")
    if case.ports == "plain":
        return text.replace("listener:.ports", "listener:$slice.ports")
    path = "[.ports[]?|.port]" if case.ports == "numbers" else "[.ports[]|{port,name}]"
    value = path.replace(".ports", "$slice.ports")
    return text.replace(path, f"if $slice.ports == null then null else {value} end")


_REPAIRS = {_fixed(case): case for case in _ORIGINALS.values()}


def _failure(index):
    text = 'Cannot index string with string "ip"' if index else "Cannot iterate over null (null)"
    return SimpleNamespace(returncode=5, stdout=b"", stderr=f"jq: error (at <stdin>:1): {text}\n".encode())


def _jq(program, payload):
    if program in _ORIGINALS:
        return _failure(_ORIGINALS[program].bad_address)
    assert program in _REPAIRS
    return _out(fixtures._expected(json.loads(payload), _REPAIRS[program]))


def test_all_templates_keep_their_original_input_and_receive_exactly_the_intended_repair():
    from scripts import endpoint_binding_controls as trial

    calls = []

    def run(program, payload):
        calls.append((program, json.loads(payload)))
        return _jq(program, payload)

    report = trial.experiment(_api(), run)
    assert report["synthetic"] is True and report["model_calls"] == 0
    summary = report["summary"]
    assert summary["requests"] == len(calls) == 112
    assert summary["cases"] == 56 and summary["exact"] == summary["partial"] == 28
    assert len(_ORIGINALS) == len(_REPAIRS) == 14
    actual = Counter()
    for (bad, before), (good, after) in zip(calls[::2], calls[1::2], strict=True):
        assert before == after and good == _fixed(_ORIGINALS[bad])
        names = tuple(item["metadata"]["name"] for item in before["items"])
        actual[bad, names] += 1
    expected = Counter()
    for reverse in (False, True):
        items = fixtures._fixture(reverse)["items"]
        for full in (False, True):
            names = tuple(item["metadata"]["name"] for item in items if not full or item.get("ports"))
            for program in _ORIGINALS:
                expected[program, names] += 1
    assert actual == expected
    text = json.dumps(report, allow_nan=False)
    for private in (
        "192.0.2.",
        "2001:db8",
        "tcp-8080",
        "chosen.ports",
        "suite.ip",
        ".items",
        "$slice",
        "jq_expr",
        "Cannot index",
        "Cannot iterate",
        "tool_call_id",
    ):
        assert private not in text


@pytest.mark.parametrize("damage", ["swapped_error", "mixed_error", "unexpected_success", "unrelated_error"])
def test_the_initial_diagnostic_must_match_the_specific_template(damage):
    from scripts import endpoint_binding_controls as trial

    def run(program, payload):
        assert program in _ORIGINALS
        if damage == "unexpected_success":
            return _out([])
        if damage == "swapped_error":
            return _failure(not _ORIGINALS[program].bad_address)
        result = _jq(program, payload)
        if damage == "mixed_error":
            result.stdout = b"{}\n"
        else:
            result.stderr = b"unrelated failure"
        return result

    with pytest.raises(ValueError):
        trial.experiment(_api(), run)


@pytest.mark.parametrize(
    "damage",
    [
        "failed",
        "malformed",
        "stderr",
        "missing_row",
        "owner",
        "ips",
        "aliases",
        "numeric_boolean",
        "wrong_slice",
        "wrapper",
    ],
)
def test_a_successful_dispatch_cannot_hide_a_malformed_or_misbound_repair(damage):
    from scripts import endpoint_binding_controls as trial

    def run(program, payload):
        if program in _ORIGINALS:
            return _jq(program, payload)
        case = _REPAIRS[program]
        if damage == "failed":
            return _failure(case.bad_address)
        if damage == "malformed":
            return SimpleNamespace(returncode=0, stderr=b"", stdout=b"{not json\n")
        if damage == "stderr":
            result = _jq(program, payload)
            result.stderr = b"unexpected warning"
            return result
        output = fixtures._expected(json.loads(payload), case)
        rows = output[0] if case.wrapped else output
        first = next(row for row in rows if row["owner"] == "first")
        second = next(row for row in rows if row["owner"] == "second")
        member = first["members"][0]
        peer = second["members"][0]
        if damage == "missing_row":
            rows.pop()
        elif damage == "owner":
            first["owner"] = "second"
        elif damage == "ips":
            member["ips"], peer["ips"] = peer["ips"], member["ips"]
        elif damage == "aliases":
            member["ports"] = member.pop("listener")
        elif damage == "numeric_boolean":
            member["active"] = int(member["active"])
        elif damage == "wrong_slice":
            member["listener"], peer["listener"] = peer["listener"], member["listener"]
        else:
            output = rows if case.wrapped else [rows]
        return _out(output)

    with pytest.raises(ValueError):
        trial.experiment(_api(), run)


def test_cli_writes_only_a_new_successful_artifact(tmp_path, monkeypatch, capsys):
    from scripts import endpoint_binding_controls as trial

    out = tmp_path / "summary.json"
    args = ["--source", "private-source", "--jq", "private-jq", "--out", str(out)]

    def fail(*args):
        raise ValueError("private-fixture")

    monkeypatch.setattr(trial, "reproduce", fail)
    with pytest.raises(SystemExit) as exc:
        trial.main(args)
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and "private" not in captured.err
    report = {"synthetic": True, "model_calls": 0, "summary": {"cases": 56}}
    monkeypatch.setattr(trial, "reproduce", lambda source, jq: report)
    assert trial.main(args) == 0 and json.loads(out.read_bytes()) == report
    monkeypatch.setattr(trial, "reproduce", lambda *args: pytest.fail("refuse before dispatch"))
    with pytest.raises(SystemExit) as exc:
        trial.main(args)
    assert exc.value.code == 2 and json.loads(out.read_bytes()) == report
