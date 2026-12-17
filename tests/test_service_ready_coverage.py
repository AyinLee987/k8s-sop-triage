"""Keep partial port evidence distinct from a complete ready-member comparison."""

from itertools import product

import pytest
import service_ready_coverage_replay as sample

from scripts import service_requirements as cli
from triage import cart_service_path, service_decision, service_requirements

_NAME = "cartservice"


def test_totals_count_unique_combinations_not_row_or_reply_orders():
    assert sample.collect()["counts"] == {
        "orders": 672,
        "cases": 168,
        "conflicts": 24,
        "controls": 72,
        "partial": 72,
        "partial_review": 72,
        "retained_matches": 36,
    }


@pytest.mark.parametrize("first", ["aligned", "slice_port"])
@pytest.mark.parametrize("variant", sample._GAPS)
def test_partial_port_rows_do_not_erase_positive_or_negative_observations(first, variant):
    expected = {
        "members": 2,
        "matched": int(first == "aligned"),
        "different": int(first == "slice_port"),
        "unresolved": 1,
    }
    for flip, reverse in product((False, True), repeat=2):
        fixture = sample._fixture(_NAME, variant, first, flip)
        messages = sample._history(_NAME, fixture, reverse)
        plan = service_decision.preview(messages, _NAME, budget=2)
        state = plan.summary
        assert state["need"] == "review_partial" and state["ready_ports"] == expected
        assert state["slice_basis"] == 3 and state["target_ready"] == expected["matched"]
        assert plan.queries == () and state["selected"] == []
        assert state["evidence"]["slice"] == [{"issued": 3, "turn": 2, "visible_from": 3}]
        by_id = {r["id"]: r for m in messages for r in m.get("tool_calls", [])}
        replies = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
        queries = {i: (by_id[k], replies[k]) for i, k in [(1, "service"), (3, "retry")]}
        visible = cart_service_path._observation(messages, _NAME, {1: 7, 3: 5}, queries)
        assert visible["basis"] == 5 and visible["ready_ports"] == expected
        summary = cart_service_path._summary(visible)
        assert "待查 1 条" in summary and "192.0" not in summary and "707" not in summary


@pytest.mark.parametrize("mapping", ["verified", "no_service", "incomplete"])
@pytest.mark.parametrize(
    "same,other,missing,need",
    [
        (1, 1, 0, "conflict"),
        (1, 1, 1, "conflict"),
        (1, 0, 1, "review_partial"),
        (0, 1, 1, "review_partial"),
    ],
)
def test_single_page_keeps_conflicting_witnesses_and_surfaces_incomplete_comparisons(
    mapping, same, other, missing, need
):
    reference = {
        "ready_addressed": same + other + missing,
        "target_ready": same,
        "target_other": other,
        "target_unresolved": missing,
    }
    assert service_requirements._need(mapping, reference) == need
    assert service_requirements._need("conflict", reference) == "review_mapping"
    label = cli._labels({need: 1})
    assert ("相互冲突" if need == "conflict" else "无法核实") in label
