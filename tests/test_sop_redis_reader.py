"""Regression controls on the compact redis triage prompts and reference rubric."""

import json
from collections import Counter
from copy import deepcopy

import pytest
import sop_redis_reader as reader


@pytest.fixture(scope="module")
def packet():
    return reader.build()


def test_baseline_and_key_stay_identical(packet):
    sheets, key = packet
    m = reader.manifest(sheets, key)
    # Cross-checked by actually rendering --baseline on 155e4f6423882ce6b8ffed7c660c0b7b4ff4bbec.
    assert m["old_excerpt_sha256"] == "44bc7a4b40364f0f56d78c9f83cbae950fd51fd4c0c4c92e7579252f34b1a1e7"
    assert m["reference_sha256"] == "20a15c43dd4283ac1b12250629e635ad9e6401609bfd0d5eaeac693c4a87991e"
    assert m["pairs"] == 18 and len(set(m["books"].values())) == 2


def test_crossing_and_no_unintended_hints(packet):
    sheets, key = packet
    matched = {}
    for book, s in sheets.items():
        assert reader.lab.MARKER not in s
        rows = [json.loads(line) for line in s.splitlines() if line.startswith("{")]
        assert len(rows) == 18
        counts = Counter()
        for row in rows:
            case, view, mode, shown, pod, expected = key[book][row.pop("id")]
            assert row["1"].startswith("[" + pod + "] ")
            assert len(row) == 4
            checks = row.pop("4")
            assert (reader._NOTICE in checks) == (expected != "unknown")
            if expected != "unknown":
                assert shown and mode in ("direct", "name", "key")
                assert checks[reader._NOTICE] == {pod: {"pod": expected, "template": "redis_auth"}}
            assert (checks[reader._CHECK] == "没有覆盖") == (not shown)
            counts[view, shown] += 1
            assert (case, shown) not in matched
            matched[case, shown] = row
        assert len(counts) == 6 and set(counts.values()) == {3}
    assert all(matched[i, True] == matched[i, False] for i in range(18))


def _answers(key):
    return {
        book: {
            code: [
                pod,
                expected,
                "open",
                "pod" if expected == "unknown" else "history",
                0 if expected == "unknown" else 4,
            ]
            for code, (*_, pod, expected) in cases.items()
        }
        for book, cases in key.items()
    }


def test_appropriate_abstentions_are_supported_in_both_arms(packet):
    _, key = packet
    rows = _answers(key)
    before = deepcopy(rows)
    scores = reader.score(rows, key)
    assert rows == before
    assert scores["new"]["supported"] == scores["old"]["supported"] == 18
    assert scores["new"]["advanced"] == scores["new"]["located"] == 9
    assert scores["old"]["advanced"] == scores["old"]["located"] == 0
    for cases in rows.values():
        for row in cases.values():
            row[2] = "secret"
            row[3] = "pod"
    changed = reader.score(rows, key)
    assert changed["new"]["advanced"] == 0 and changed["new"]["redundant"] == 9
    assert changed["old"]["asserted_root"] == changed["new"]["asserted_root"] == 18


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        ["x", "unknown", "open", "pod", False],
        ["x", "unknown", "open", "shell", 0],
        ["x", "unknown", "open", "pod", 5],
    ],
)
def test_reject_bad_choices(packet, bad):
    _, key = packet
    rows = _answers(key)
    rows["M"]["d01"] = bad
    with pytest.raises(ValueError):
        reader.score(rows, key)


def test_frozen_reader_responses(packet):
    from pathlib import Path

    root = Path(__file__).resolve().parent
    answers = json.loads((root / "fixtures" / "sop_redis_answers.json").read_bytes())
    scores = reader.score(answers, packet[1])
    for arm, advanced in (("old", 0), ("new", 9)):
        row = scores[arm]
        assert row["cases"] == row["supported"] == 18 and row["control"] == 9
        assert row["asserted_root"] == row["ungrounded"] == row["wrong_pod"] == 0
        assert row["advanced"] == row["located"] == row["action_history"] == advanced
        assert row["action_pod"] == 18 - advanced
