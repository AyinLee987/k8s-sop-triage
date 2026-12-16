"""Test two withheld gRPC controls against the frozen decision function."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from experiments.business import cart_boundary as lab
from experiments.business import cart_challenges as challenge

CASES = (
    ("catalog_error", 500, "Unavailable", "none", 1, False, False, False, 0, "none", "none"),
    ("empty_resolver", 500, "OK", "Unavailable", 0, False, False, False, 0, "rejected", "none"),
    ("dial_failed", 500, "OK", "Unavailable", 1, True, False, False, 0, "accepted", "none"),
    ("intercepted", 500, "OK", "Unavailable", 1, True, True, False, 0, "accepted", "none"),
    ("before_write", 500, "OK", "Unavailable", 1, True, True, True, 0, "accepted", "Unavailable"),
    ("after_write", 500, "OK", "Unavailable", 1, True, True, True, 2, "accepted", "Unavailable"),
    ("success", 302, "OK", "OK", 1, True, True, True, 2, "accepted", "OK"),
    ("config_rejected", 500, "OK", "Unavailable", 1, False, False, False, 0, "rejected", "none"),
    ("post_handler", 500, "OK", "Unavailable", 1, True, True, True, 2, "accepted", "OK"),
)


@pytest.fixture
def rows():
    return [dict(zip(challenge.FIELDS, row, strict=True)) for row in CASES]


@pytest.fixture
def baseline(rows, monkeypatch, tmp_path):
    old = [{k: r[k] for k in lab.FIELDS} for r in rows[:7]]
    monkeypatch.setattr(lab, "capture", lambda _: old)
    return lab.run(tmp_path)


def test_two_unseen_conditions_produce_different_kinds_of_false_certainty(rows, baseline):
    report = challenge.evaluate(baseline, rows)
    assert report == challenge.evaluate(baseline, rows[::-1])
    assert report == json.loads(json.dumps(report))
    assert report["summary"] == {
        "fixed_order": {"correct": 2, "wrong": 0, "unresolved": 4, "contradiction": 1, "reads": 18},
        "keep_first": {"correct": 5, "wrong": 2, "unresolved": 0, "contradiction": 0, "reads": 19},
        "adaptive": {"correct": 5, "wrong": 2, "unresolved": 0, "contradiction": 0, "reads": 17},
        "direct": {"verified_findings": 7, "reads": 21, "explicit_units": 3, "missing_abstentions": 21},
    }
    assert len(report["replays"]) == 7
    a, b = [r for r in report["replays"] if r["new"]]
    assert a["case"] == "config_rejected" and b["case"] == "post_handler"
    for policy in ("adaptive", "keep_first"):
        early = a["frozen"][policy]
        assert early["answer"] == "dial_failed" and early["unread_differences"] == ["dialed"]
        late = b["frozen"][policy]
        assert late["answer"] == "after_write" and late["unread_differences"] == []
    assert a["frozen"]["fixed_order"]["history"] == [["addresses", 1], ["dialed", False]]
    assert a["frozen"]["fixed_order"]["outcome"] == "contradiction"
    assert b["frozen"]["fixed_order"]["outcome"] == "unresolved"
    assert a["direct"]["finding"] == "nonempty_update_rejected"
    assert a["direct"]["units_observed"] is None
    assert b["direct"]["finding"] == "method_ok_with_units"
    assert b["direct"]["units_observed"] == 2
    for r in report["replays"]:
        assert r["missing_checks"] == [op for op, value in r["direct"]["history"]]
        assert len(set(r["missing_checks"])) == 3


def test_old_policy_sees_the_same_alternatives_and_only_the_requested_value(rows, baseline, monkeypatch):
    decide = challenge.frozen.decide
    calls = []

    def restricted(worlds, available, history):
        assert tuple(w.case for w in worlds) == tuple(r[0] for r in CASES[1:6])
        assert "resolver_ack" not in available and "method_status" not in available
        assert all(k in available for k, v in history)
        calls.append(len(history))
        return decide(worlds, available, history)

    monkeypatch.setattr(challenge.frozen, "decide", restricted)
    challenge.evaluate(baseline, rows)
    assert calls.count(0) == 7 * 3 and max(calls) == 3


def test_direct_decision_never_gets_the_case_or_unread_fields():
    sent = []
    replies = iter((("dialed", True), ("method_status", "OK"), ("units", 0)))

    def read(op):
        expected, value = next(replies)
        assert op == expected
        sent.append(op)
        return value

    disputed = challenge._direct(read)
    assert sent == ["dialed", "method_status", "units"]
    assert disputed["finding"] == "method_ok_without_units"
    assert disputed["units_observed"] == 0


@pytest.mark.parametrize("index", range(9))
@pytest.mark.parametrize("key", ["resolver_ack", "method_status", "addresses", "case", "units"])
def test_reject_any_ambiguous_field(index, key, rows, baseline):
    row = rows[index]
    row[key] = float(row[key]) if key in {"addresses", "units"} else "unexpected"
    with pytest.raises(ValueError):
        challenge.evaluate(baseline, rows)


@pytest.mark.parametrize("key", ["method_status", "resolver_ack"])
def test_a_new_case_cannot_hide_the_decisive_difference(rows, baseline, key):
    i, other = (-1, 5) if key == "method_status" else (-2, 2)
    rows[i][key] = rows[other][key]
    with pytest.raises(ValueError):
        challenge.evaluate(baseline, rows)


def test_duplicate_controls_incorrect_size_or_extra_fields(rows, baseline):
    for bad in [rows[:-1], rows + [rows[0]], rows[:-1] + [rows[0]], None, tuple(rows), [*rows[:-1], None]]:
        with pytest.raises(ValueError):
            challenge.evaluate(baseline, bad)
    rows[-1]["hidden"] = False
    with pytest.raises(ValueError):
        challenge.evaluate(baseline, rows)


def test_baseline_checked_before_go_and_repeat_cannot_drift(rows, baseline, monkeypatch, tmp_path):
    changed = deepcopy(rows)
    changed[-1]["method_status"] = "Unavailable"
    sequence = iter((rows, changed))
    monkeypatch.setattr(challenge, "capture", lambda _: next(sequence))
    for invalid in [0, 21, "3", 1.0, False]:
        with pytest.raises(ValueError):
            challenge.run(tmp_path, baseline, invalid)
    with pytest.raises(ValueError):
        challenge.run(tmp_path, dict(baseline, version=True), 1)
    with pytest.raises(ValueError):
        challenge.run(tmp_path, baseline, 2)
    with pytest.raises(StopIteration):
        next(sequence)


def test_json_duplicate_on_go_event_or_inside_observation():
    name = "TestCartChallenges"
    passed = json.dumps({"Test": name, "Action": "pass"})
    line = "CART_CHALLENGES=" + '[{"units":0,"units":2}]\n'
    raw = json.dumps({"Test": name, "Action": "output", "Output": line})
    for event in (raw, '{"Output":"extra",' + raw[1:].replace('0,\\"units\\":2', "0")):
        process = SimpleNamespace(stdout=(event + "\n" + passed + "\n").encode(), returncode=0)
        with pytest.raises(ValueError):
            challenge.catalog_path._read_result(process, name, "CART_CHALLENGES=")


def test_cli_round_trip_and_no_replacement(tmp_path, baseline, rows, monkeypatch, capsys):
    source = tmp_path / "fixture"
    old, out = tmp_path / "old.json", tmp_path / "new.json"
    old.write_text(json.dumps(baseline), encoding="utf8")
    calls = []

    def simulated(root):
        calls.append(root)
        return rows

    monkeypatch.setattr(challenge, "capture", simulated)
    args = ["--source", str(source), "--baseline", str(old), "--out", str(out), "--repeats", "3"]
    assert challenge.main(args) == 0
    saved = out.read_bytes()
    report = json.loads(saved)
    assert report["summary"] == json.loads(capsys.readouterr().out)
    assert report["cases"] == rows and report["repeats"] == 3
    with pytest.raises(SystemExit):
        challenge.main(args)
    assert out.read_bytes() == saved and calls == [source] * 3

    def broken(_):
        raise RuntimeError("PRIVATE_MOCK")

    monkeypatch.setattr(challenge, "capture", broken)
    replacement = tmp_path / "other.json"
    args[5] = str(replacement)
    with pytest.raises(SystemExit) as failure:
        challenge.main(args)
    assert failure.value.code == 2 and not replacement.exists()
    err = capsys.readouterr().err
    assert "PRIVATE_MOCK" not in err and str(source) not in err
