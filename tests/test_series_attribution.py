"""Synthetic examples of what a pre-payment interval does and does not identify."""

import json
from copy import deepcopy

import pytest
from test_decision_preview_observer import _walk
from test_decision_previews import _check, _run
from test_decision_series import _history, _pending
from test_series_edit import PRIVATE, ROW, VALUES, root

from triage import series_attribution as review


@pytest.mark.parametrize("duration", [5, 6, 138, 157, 173, 221, 226, 999999999])
def test_input_duration_is_preserved_in_all_three_different_dominant_legs(duration):
    examples = review.partitions(duration)
    assert len(examples) == 3
    for k, parts in enumerate(examples):
        assert len(parts) == 3 and min(parts) > 0 and sum(parts) == duration
        assert parts[k] > duration / 2


@pytest.mark.parametrize("invalid", [True, 4, 0, -1, "5", 5.0, 1000000000, None])
def test_no_unsupported_decomposition(invalid):
    assert review.partitions(invalid) is None


@pytest.mark.parametrize(
    "reason",
    [
        "app",
        "unknown",
        "unrelated",
        "ambiguous",
        "duplicate",
        "wrong_count",
        "small",
        "other_series",
        "signed",
        "preamble_only",
        "bad_turn",
        "tool",
        "negated",
    ],
)
def test_only_one_explicit_series_in_the_same_network_cause_is_considered(reason):
    item = root()
    turn = 1
    if reason == "app":
        item["mechanism"] = "app"
    if reason == "unknown":
        item["mechanism"] = "unknown"
    if reason == "unrelated":
        item["object"] = "boutique/Deployment/productcatalogservice"
    if reason == "ambiguous":
        item["object"] = "boutique/Deployment/checkoutservice and boutique/Deployment/cartservice"
    if reason == "duplicate":
        item["evidence"] = [ROW, ROW]
    if reason == "wrong_count":
        item["evidence"] = [ROW.replace("7 单", "5 单")]
    if reason == "small":
        item["evidence"] = [ROW.replace("138/", "4/")]
    if reason == "negated":
        item["evidence"] = ["不能确认" + ROW]
    if reason == "preamble_only":
        item["evidence"] = []
    pending = _pending(item, root() if reason == "other_series" else root(evidence=[]))
    if reason == "preamble_only":
        pending["reasoning_content"] = ROW
    if reason == "signed":
        pending["signature"] = "private"
    if reason == "tool":
        pending["tool_calls"] = [{}]
    if reason == "bad_turn":
        turn = True
    assert review.check(pending, turn) is None


@pytest.mark.parametrize("scope", ["fields", "answer", "all"])
def test_network_and_arithmetic_questions_do_not_depend_on_each_other(scope):
    item = root(explains="实测中位 173ms", cause="延迟约 138–224ms")
    rows = [*_history(), _pending(item)]
    saved = deepcopy(rows)
    assert "interval_check" not in _check(rows, scope=scope)
    result = _check(rows, scope=scope, evidence=True)
    assert not result["answer"] and not result["tool"]
    assert "sample_check" not in result and "payment_check" not in result
    facts = result["interval_check"]
    assert facts == {
        "turn": 1,
        "field": "root_causes.0.mechanism",
        "basis": "root_causes.0.evidence.1",
        "state": "check_independent_evidence",
        "count": 7,
        "median_ms": 173,
        "hypothetical_ms": [[171, 1, 1], [1, 171, 1], [1, 1, 171]],
    }
    actor, alerts = _walk(rows, scope, evidence=True)
    assert actor.interval_check == facts and not alerts
    actor.inspect_choices(None)
    assert actor.interval_check is None and rows == saved


def test_cli_labels_assumptions_does_not_serialize_series_or_claim_a_cause_change():
    args = json.dumps([*_history(), _pending(root())]).encode()
    note = json.loads(_run(args, "--json", "--evidence").stdout)
    assert len(note["interval_checks"]) == 1 and note["selected"] == 0
    text = _run(args, "--evidence").stdout.decode()
    assert all(k in text for k in ("数字只是假设", "1 + 171 + 1", "另核网络侧证据", "两个时刻"))
    assert all(k not in str(note) + text for k in (PRIVATE, VALUES, "checkoutservice"))
    assert "这些间隔" not in _run(args).stdout.decode()
