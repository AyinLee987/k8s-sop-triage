"""Offline port controls with synthetic Holmes and jq doubles only."""

import json
from collections import Counter
from types import SimpleNamespace

import pytest
from test_endpoint_dispatch_repro import _api, _out

from scripts import endpoint_port_controls as trial

_INPUTS = (".port", "{name}", "{protocol}", "{appProtocol}", "{name,port,protocol,appProtocol}")
_BAD = {".items[] | {e:[.endpoints[]? | {p:[.ports[] | " + x + "]}]}" for x in _INPUTS}
_BOUND = {
    ".items[] | . as $slice | {e:[.endpoints[]? | {p:if $slice.ports == null then null else "
    "[$slice.ports[] | " + x + "] end}]}": x
    for x in _INPUTS
}
_FLAT = {
    ".items[] | {p:[.ports[]? | " + x + "]}": x
    for x in (*_INPUTS, "{port,protocol:.appProtocol}", "{protocol:.name,port:.protocol,name:.port,appProtocol}")
}


def _jq(program, payload):
    if program in _BAD:
        error = b"jq: error (at <stdin>:1): Cannot iterate over null (null)\n"
        return SimpleNamespace(returncode=5, stderr=error, stdout=b"")
    view = _BOUND.get(program) or _FLAT[program]

    def project(port):
        if view == ".port":
            return port["port"]
        result = {}
        for member in view[1:-1].split(","):
            alias, _, field = member.partition(":.")
            result[alias] = port[field or alias]
        return result

    rows = []
    for item in json.loads(payload)["items"]:
        ports = [project(p) for p in item["ports"]]
        if program in _BOUND:
            rows.append({"e": [{"p": ports} for _ in item["endpoints"]]})
        else:
            rows.append({"p": ports})
    return _out(rows)


def test_single_fields_aliases_nulls_and_separate_replies():
    calls = []

    def run(program, payload):
        calls.append((program, payload))
        return _jq(program, payload)

    report = trial.experiment(_api(), run)
    assert report["synthetic"] and report["model_calls"] == 0
    assert report["summary"] == {
        "cases": 30,
        "requests": 64,
        "single_page": 8,
        "partial": 9,
        "none": 13,
        "broad_only": 11,
        "detailed_only": 4,
        "first_full_changed": 1,
    }
    assert len(calls) == report["summary"]["requests"]
    initial = Counter()
    for program, payload in calls:
        if program in _BAD:
            initial[program] += 1
            original = payload
        else:
            assert payload == original
    assert set(initial) == _BAD and sum(initial.values()) == 30
    for private in ("TCP", "UDP", "8080", ".items", "$slice", "jq_expr", "synthetic-", "Cannot iterate"):
        assert private not in json.dumps(report)


@pytest.mark.parametrize("damage", ["diagnostic", "stderr", "swap", "alias", "nested", "null"])
def test_invalid_jq_results_fail_closed(damage):
    def run(program, payload):
        output = _jq(program, payload)
        if program in _BAD:
            if damage == "diagnostic":
                output.stderr = b"wrong diagnostic"
            return output
        if damage == "stderr":
            output.stderr = b"unexpected warning"
            return output
        rows = [json.loads(line) for line in output.stdout.splitlines()]
        if damage == "swap":
            rows.reverse()
        elif damage == "alias" and ".appProtocol" in program:
            rows[0]["p"][0]["transport"] = rows[0]["p"][0].pop("protocol")
        elif damage == "nested" and program in _BOUND:
            rows[1]["e"][0]["p"] = rows[0]["e"][0]["p"]
        elif damage == "null" and program in _BOUND and rows[1]["e"][0]["p"][0].get("port", 1) is None:
            rows[1]["e"][0]["p"][0]["port"] = 8443
        return _out(rows)

    with pytest.raises(ValueError):
        trial.experiment(_api(), run)


def test_cli_writes_only_new_successful_output(tmp_path, monkeypatch, capsys):
    path = tmp_path / "summary.json"
    args = ["--source", "private-source", "--jq", "private-jq", "--out", str(path)]

    def fail(*args):
        raise ValueError("private-fixture")

    monkeypatch.setattr(trial, "reproduce", fail)
    with pytest.raises(SystemExit) as exc:
        trial.main(args)
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not path.exists() and not captured.out and "private" not in captured.err
    report = {"synthetic": True, "model_calls": 0, "summary": {"cases": 30}}
    monkeypatch.setattr(trial, "reproduce", lambda *args: report)
    assert trial.main(args) == 0 and json.loads(path.read_bytes()) == report
    assert json.loads(capsys.readouterr().out) == report["summary"]
    monkeypatch.setattr(trial, "reproduce", lambda *args: pytest.fail("must refuse before dispatch"))
    with pytest.raises(SystemExit):
        trial.main(args)
    assert json.loads(path.read_bytes()) == report
