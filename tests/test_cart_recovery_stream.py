"""Verify the last-completion reader against message history alone."""

from copy import deepcopy

import pytest
from test_cart_recovery_assist import CART, CONVERT, QUOTE, _trial

from scripts import cart_recovery_stream as stream


@pytest.mark.parametrize("reasons", [[CART], [QUOTE], [CONVERT], [CART, CART]])
@pytest.mark.parametrize("mode", stream.study.control._MODES)
@pytest.mark.parametrize("reverse", [True, False])
def test_terminal_reader_cites_a_complete_service_pair_without_receipts(reasons, mode, reverse):
    result, _, messages = _trial(reasons, mode=mode, reverse=reverse)
    before = deepcopy(messages)
    response = stream._answer(messages)
    assert messages == before
    assert response == stream._expected(result)
    assert response["basis"] == {"service": [3], "slice": [4]}
    assert response["counts"]["pending"] == 2 * len(reasons)
    assert len(response["pairs"]) == len(reasons)
    assert (response["selector"] == "different") == (mode == "selector")
    assert (response["need"] == "matched") == (mode in ("selector", "aligned"))
    assert all(
        w not in repr(response) for w in ("private", "http.req.id", "jq_expr", "tool_call_id", "rpc error")
    )


@pytest.mark.parametrize(
    "reasons,state", [(["missing"], "unresolved"), (["conflict"], "conflict"), ([CART, QUOTE], "ambiguous")]
)
def test_held_prefix_has_no_service_judgment(reasons, state):
    result, _, messages = _trial(reasons)
    assert stream._answer(messages) == {"counts": result.counts, "state": state}


@pytest.mark.parametrize("end", [0, 1, 2, 3, 4, 5, 6])
def test_checked_case_cannot_finish_on_truncated_history(end):
    _, _, messages = _trial([CART])
    with pytest.raises(ValueError):
        stream._answer(messages[:end])


def test_swapping_only_service_evidence_changes_terminal_result():
    initial, _, ok = _trial([CART])
    changed, _, bad = _trial([CART], mode="selector")
    assert ok[:5] == bad[:5] and initial.counts == changed.counts
    assert stream._answer(ok)["selector"] == "matches"
    assert stream._answer(bad)["selector"] == "different"


def test_unverified_or_nonfresh_identifier_does_not_extend_the_stream():
    from types import SimpleNamespace

    sc = SimpleNamespace(
        inputs=[None],
        batches=[None],
        completed=[None],
        schedule=["log"],
        workers=["log"],
        gates={"log": None},
        decorate=lambda b: None,
    )
    with pytest.raises(ValueError):
        stream._Pool._extend(SimpleNamespace(sc=sc), {"tool_calls": [{"id": "log"}]})
    assert len(sc.batches) == 1
