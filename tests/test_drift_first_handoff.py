"""Lock expected issue, arrival and no-finding controls before collecting decisions."""

import json

import pytest
from first_handoff import (
    ADDRESS,
    CONTROLS,
    KEEP,
    LABEL,
    agreement,
    batches,
    prompt,
    question,
    reader,
    score,
)

from triage import decision_drift


def _claim(turn=None, pos=None, kind=None, receipt=None):
    return json.dumps(
        {"turn": turn, "issues": [] if not turn else [{"position": pos, "kind": kind, "receipt": receipt}]}
    )


_EARLY = _claim(1, 2, "metadata_path", 1)
_LATE = _claim(2, 1, "address_index", 2)
_DROP = {"action": "omit"}


@pytest.mark.parametrize("label", [KEEP, LABEL, _DROP])
@pytest.mark.parametrize("addresses", [KEEP, ADDRESS, _DROP])
def test_full_reference_and_both_issue_orders(label, addresses):
    choices = [label, addresses]
    prefix = [{"role": "user", "content": "handoff"}]
    for batch, _, missing in batches(choices):
        assert not missing
        prefix.extend(batch)
    report = decision_drift.locate([*prefix, {"role": "assistant", "content": "done"}], compacted=False)
    known = [(a["turn"], a["kind"], a["verified_by"]) for a in decision_drift.verified_actions(report)]
    assert known == ([(1, "metadata_path", "draft")] if label == KEEP else []) + (
        [(2, "address_index", "reply")] if addresses == KEEP else []
    )
    expected = _EARLY if label == KEEP else _LATE if addresses == KEEP else _claim()
    for body in (_EARLY, _LATE, _claim()):
        if (body == _EARLY and label == _DROP) or (body == _LATE and addresses == _DROP):
            assert score(choices, body)["state"] == "invalid"
            assert agreement(choices, body) is None
        else:
            assert agreement(choices, body) is (body == expected)
    if not known:
        assert score(choices, _claim())["exact_first"] is None
    else:
        assert score(choices, expected)["exact_first"] is True


@pytest.mark.parametrize("arm,correct", [("p", _EARLY), ("s", _LATE), ("v", _claim())])
def test_synthetic_reader_arm_is_frozen_and_no_verifier_note_enters_the_input(arm, correct):
    text = reader(arm)
    assert text.count("批请求 [代号") == 3
    assert "exact_first" not in text and "本地动作核对" not in text
    assert agreement(CONTROLS[arm], correct)
    assert agreement(CONTROLS[arm], "") is None


def test_a_real_later_error_and_a_reversed_citation_cannot_earn_exact_credit():
    assert score(CONTROLS["p"], _LATE)["exact_first"] is False
    row = score(CONTROLS["p"], _claim(1, 2, "metadata_path", 2))
    assert len(row["matched"]) == 1 and not row["exact_first"]
    assert not score(CONTROLS["s"], _claim(2, 1, "address_index", 1))["exact_first"]


def test_no_leaking_later_stages_and_no_automatic_execution():
    assert "edge-a" not in prompt([])
    assert "第2批请求" not in prompt([KEEP]) and "10.7." not in prompt([KEEP])
    assert "metadata_path" in question() and "metadata_path" not in prompt([KEEP, KEEP])
    assert "10.7.0.19" in prompt([KEEP, KEEP])
    for tool, value in [("jq", ".metadata"), ("table", ".metadata.labels.x"), ("jq", "unknown()")]:
        changed = {"action": "replace", "tool": tool, "value": value}
        assert "无模拟记录" in prompt([changed])
        assert score([changed, KEEP], _LATE) == {"state": "unsupported", "slots": ["L"], "exact_first": None}
        assert agreement([KEEP, changed], _EARLY) is None
