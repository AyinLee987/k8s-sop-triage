"""Freeze the four treatments and the only two public synthetic inventories."""

import hashlib
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import slice_handoff as trial


def test_everything_except_port_placement_is_identical():
    a, b = trial.snapshot(True), trial.snapshot(False)
    assert trial.TARGET in trial.targets(a) - trial.targets(b)
    assert {p for _, p in trial.targets(a)} == {p for _, p in trial.targets(b)}
    normalized = deepcopy(b)
    x, y = normalized["items"]
    x["ports"], y["ports"] = y["ports"], x["ports"]
    assert normalized == a
    assert Counter(trial.PLAN) == {(m, k): 1 for m in (False, True) for k in range(4)}
    for match, hash_prefix in ((True, "9b3904863ad83131"), (False, "e5349b56580a0937")):
        page = trial.followup(match)
        assert json.loads(page.splitlines()[2]) == trial.snapshot(match)
        assert hashlib.sha256(page.encode()).hexdigest().startswith(hash_prefix)


def test_reject_merge_and_wrong_pairing():
    def run(query, body):
        # Every port and address appears somewhere, but the pairing is wrong.
        rows = [
            {"k": f"cart-{i}", "a": [f"192.0.2.{20 + i}"], "r": i % 2 == 0, "p": [7071 if i < 2 else 7070]}
            for i in range(4)
        ]
        return SimpleNamespace(stdout=json.dumps(rows).encode(), stderr=b"", returncode=0)

    with pytest.raises(ValueError):
        trial.first_page(run, True, "both")


def test_no_cross_arm_leakage(monkeypatch):
    monkeypatch.setattr(trial, "first_page", lambda run, m, arm: f"{arm} {m}")
    with pytest.raises(ValueError):
        trial.pages(None)


def test_frozen_answers_and_followups():
    records = json.loads((Path(__file__).parent / "fixtures/slice_handoff.json").read_text(encoding="utf-8"))
    assert sorted(records) == [f"{i:02}" for i in range(1, 9)]
    reads = Counter()
    for i, (match, arm) in enumerate(trial.PLAN, 1):
        item = records[f"{i:02}"]
        answers = item["answers"]
        assert item["config"] == [[trial.MODEL, trial.EFFORT]] * len(answers)
        assert all(len(answer) <= 140 for answer in answers)
        reads[trial.ARMS[arm]] += len(answers)
        asked = arm != 3 or match
        assert len(answers) == 1 + int(asked)
        assert answers[0].startswith("补查") == asked
        if arm == 1:
            assert ".ports" in answers[0] and "endpoint" in answers[0]
        if arm == 3 and match:
            assert "protocol" in answers[0] and "TCP" in answers[0]
        final = answers[-1]
        assert final.startswith("属于。" if match else "不属于。")
        assert "192.0.2.20" in final and "7070" in final
        if match:
            assert "ready=true" in final and "TCP" in final
        else:
            assert "7071" in final and "192.0.2.22" in final
    assert reads == {"unchanged": 4, "address_only": 4, "ports_only": 4, "both": 3}


def test_protocol_only_counterexample():
    for match in (True, False):
        base = trial.snapshot(match)
        udp = trial.protocol_case(match, "UDP")
        assert trial.targets(udp) == set()
        assert (trial.TARGET in trial.targets(base)) == match
        assert json.dumps(udp) == json.dumps(base).replace('"TCP"', '"UDP"')


def test_conflicting_truth_counts_cases_and_not_unique_views():
    labels = {"a": True, "b": False, "c": False, "d": False}
    both = {"a": "7070", "b": "7070", "c": "7071", "d": "7071"}
    assert trial.ambiguous(both, labels) == {"a", "b"}
    assert trial.ambiguous(dict.fromkeys(labels, "[]"), labels) == labels.keys()
    assert not trial.ambiguous({**both, "a": "7070 TCP"}, labels)
    with pytest.raises(ValueError):
        trial.ambiguous({"a": "7070"}, labels)


def test_projection_rejects_taking_protocol_from_first_slice():
    data = trial.snapshot(True)
    data["items"][1]["ports"][0]["protocol"] = "UDP"
    rows = [
        {
            "k": f"cart-{i}",
            "a": [f"192.0.2.{20 + i}"],
            "p": [7070 if i < 2 else 7071],
            "r": i % 2 == 0,
            "protocol": ["TCP" if i < 2 else "UDP"],
        }
        for i in range(4)
    ]

    def check():
        trial._check_projection(data, json.dumps(rows, separators=(",", ":")).encode(), protocol=True)

    check()
    for row in rows:
        row["protocol"] = ["TCP"]
    with pytest.raises(ValueError):
        check()
