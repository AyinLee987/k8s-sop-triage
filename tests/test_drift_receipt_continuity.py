"""Once a complete batch is read, changing its evidence cannot silently move first drift."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_decision_log_time import _time
from test_drift_self_review import _answer, _sent
from test_table_columns import _service
from test_table_container_retry import _deployment, _failed
from test_tool_localization_query import _raw

from triage import drift_prompt
from triage.decision_drift_observer import DriftObserver


def _batches(fail=True, *, terminal=False, tie=False):
    def build(bad):
        initial = [_failed() if bad else _deployment(count=1)]
        if tie:
            initial.append(_service())
        return _raw(initial, *([] if terminal else [[_time()]]))["messages"]

    h, g = build(fail), build(not fail)
    i, j = [n for n, m in enumerate(h) if m["role"] == "assistant"][:2]
    assert h[: i + 1] == g[: i + 1] and h[j:] == g[j:]
    order = [call["id"] for call in h[i]["tool_calls"]]
    for seq in (h, g):
        seq[i + 1 : j] = sorted(seq[i + 1 : j], key=lambda r: order.index(r["tool_call_id"]))
        assert [r["tool_call_id"] for r in seq[i + 1 : j]] == order
        for message in seq[i:j]:
            message.pop("token_count", None)
    assert h[i + 1]["content"] != g[i + 1]["content"]
    actor = DriftObserver(h[:i], check_answer=True, **_ARGS)
    _send(actor, h[:i], h[i])
    return actor, h[:j], g[:j], h[j:]


def _send(actor, history, response):
    model = _model(response)
    _inspect(actor, model)
    _choose(actor, history, model, tools=_tools())


def _read(actor, rows):
    result = actor.first_verified_after_replies(rows, compacted=False)
    return [a["issued"] for a in result["first_verified"]] if result else None


@pytest.mark.parametrize("fail", [True, False])
@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("reread", [False, True])
def test_opposite_receipt_cannot_move_erase_or_add_a_first_finding(fail, terminal, reread):
    actor, rows, changed, later = _batches(fail, terminal=terminal)
    assert _read(actor, rows) == ([1] if fail else [])
    if reread:
        assert _read(actor, changed) is None and actor.active
    _send(actor, changed, later[0])
    assert not actor.active and actor.current is actor.latest is actor.answer_checks is None
    assert actor.observed == 1 and not actor.first_verified


def test_no_authenticated_receipt_before_first_read_and_no_lock_on_format_failure():
    actor, rows, changed, later = _batches()
    assert not actor.paired_issues(rows, compacted=False)
    assert not actor.log_exclusions(rows, compacted=False)
    assert actor.log_citation_checks(rows, compacted=False, draft="unreadable")["state"] == "not_checked"
    assert actor.first_verified_after_replies(rows, compacted=True) is None
    assert _read(actor, changed) == []
    assert _read(actor, rows) is None
    _send(actor, changed, later[0])
    assert actor.observed == 2 and [a["issued"] for a in actor.first_verified] == [2]


def test_rejected_reread_retains_original_basis_and_new_turn_replaces_it():
    actor, rows, changed, later = _batches()
    assert _read(actor, rows) == [1]
    assert _read(actor, changed) is None
    assert actor.begin_self_review(changed, compacted=False, sent=None) is None
    assert _read(actor, deepcopy(rows)) == [1]
    _send(actor, rows, later[0])
    current = rows + later[:2]
    assert _read(actor, current) == [1] and actor.observed == 2
    assert _read(actor, changed + later[:2]) is None
    _send(actor, current, later[2])
    assert actor.observed == 3 and actor.answer_checks and actor.first_verified[0]["issued"] == 1


def test_first_read_can_be_reverse_delivery_but_reordering_afterwards_is_a_change():
    actor, rows, _, later = _batches(tie=True)
    reverse = [*rows[:-2], rows[-1], rows[-2]]
    assert _read(actor, rows[:-1]) is None
    assert _read(actor, reverse) == [1, 2]
    assert _read(actor, rows) is None
    assert [p["issued"] for p in actor.first_verified] == [2]
    _send(actor, reverse, later[0])
    assert [p["issued"] for p in actor.first_verified] == [1, 2]


def test_memoized_reply_order_also_protects_choice_without_reread():
    actor, rows, _, later = _batches(tie=True)
    assert _read(actor, rows) == [1, 2]
    _send(actor, [*rows[:-2], rows[-1], rows[-2]], later[0])
    assert actor.observed == 1 and actor.current is None


@pytest.mark.parametrize("key", ["content", "status", "error", "return_code"])
def test_changed_receipt_fields_do_not_replace_a_prior_read(key):
    actor, rows, _, _ = _batches()
    assert _read(actor, rows) == [1]
    clone = deepcopy(rows)
    clone[-1][key] = 1 if key == "return_code" else "other"
    assert _read(actor, clone) is None
    assert _read(actor, rows) == [1]


def test_first_read_cannot_be_partial_or_have_a_temporary_suffix():
    actor, rows, changed, _ = _batches(tie=True)
    for marker in drift_prompt._TEMPORARY_MARKS:
        altered = deepcopy(rows)
        altered[-1]["content"] += marker
        assert _read(actor, altered) is None
    assert _read(actor, rows[:-1]) is None
    assert _read(actor, changed) == [2]


@pytest.mark.parametrize("cache", [None, False, -1, 9])
@pytest.mark.parametrize("offset", [-1, -2])
def test_valid_cache_can_be_added_then_cannot_be_removed_or_changed(cache, offset):
    actor, rows, _, later = _batches()
    assert _read(actor, rows) == [1]
    extra = [dict(reversed(list(m.items()))) for m in rows]
    extra[offset]["token_count"] = 8
    assert _read(actor, extra) == [1]
    altered = deepcopy(extra)
    if cache is None:
        altered[offset].pop("token_count")
    else:
        altered[offset]["token_count"] = cache
    assert _read(actor, altered) is None
    _send(actor, extra, later[0])
    assert actor.observed == 2 and [p["issued"] for p in actor.first_verified] == [1]


def test_first_self_review_does_not_allow_replacing_the_receipt_used_to_score_it():
    actor, rows, changed, later = _batches()
    finish = actor.begin_self_review(rows, compacted=False, sent=_sent(rows))
    assert finish and _read(actor, changed) is None
    assert finish(_answer((1, "container_index")))["matched"] == [
        {"kind": "container_index", "issued": 1, "verified_by": "reply"}
    ]
    _send(actor, changed, later[0])
    assert actor.current is None and actor.observed == 1


def test_temporary_prompt_cannot_become_the_reference_or_a_later_choice():
    actor, rows, changed, later = _batches()
    copy = actor.next_verified_input(rows, compacted=False, max_added_bytes=1024)
    assert copy and copy != rows
    assert _read(actor, changed) is None and _read(actor, copy) is None
    _send(actor, rows, later[0])
    assert [p["issued"] for p in actor.first_verified] == [1]


def test_observer_itself_checks_the_batch_even_if_the_reader_does_not():
    actor, rows, changed, _ = _batches(tie=True)
    calls = []

    def permissive(history):
        calls.append(len(history))
        return {"through_turn": 1, "pages": []}

    contaminated = deepcopy(rows)
    contaminated[-1]["content"] += drift_prompt._ASSERTION
    assert actor._completed(rows[:-1], False, permissive) is None
    assert actor._completed(contaminated, False, permissive) is None
    assert calls == [len(rows) - 1, len(rows)]
    assert actor._completed(changed, False, permissive) == {"through_turn": 1, "pages": []}
    assert _read(actor, rows) is None
    assert _read(actor, changed) == [2]


@pytest.mark.parametrize("terminal", [True, False])
@pytest.mark.parametrize("offset", [-1, -2])
@pytest.mark.parametrize("count,accepted", [(0, True), (2**63 - 1, True), (2**63, False)])
def test_new_counter_limits_also_hold_on_direct_choice(terminal, offset, count, accepted):
    actor, rows, _, later = _batches(terminal=terminal)
    assert _read(actor, rows) == [1]
    rows[offset]["token_count"] = count
    _send(actor, rows, later[0])
    assert (actor.current is not None) is accepted
    assert actor.observed == 1 + int(accepted)
