"""A projection-only draft never turns malformed JSON into a callable request."""

from copy import deepcopy

import pytest
from test_dispatch_draft_mixed import _ORDER, _mixed, _safe
from test_log_arguments import FIXED, broken
from test_log_filter_dispatch import _batch, _request
from test_query_arguments import broken as query_broken
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced

from triage import dispatch_draft, dispatch_review, holmes_io


@pytest.mark.parametrize("order", [_ORDER, _ORDER[::-1], ("endpoint", "log", "other", "verify", "table")])
@pytest.mark.parametrize("reverse", [False, True])
def test_keep_the_original_malformed_request_and_same_correction_alongside_manual_items(order, reverse):
    messages, _ = _mixed(order)
    if reverse:
        messages[3:6] = reversed(messages[3:6])
    pristine = deepcopy(messages)
    full = dispatch_draft.prepare(messages)
    original = dispatch_review.plan(messages)
    selected = dispatch_draft.prepare(tuple(messages), projections_only=True)
    _safe(selected)
    assert full.state == selected.state == "ready"
    assert selected.positions == tuple(i for i, k in enumerate(order, 1) if k in ("endpoint", "table"))
    expected = deepcopy(full.message)
    log = order.index("log")
    expected["tool_calls"][log] = pristine[-1]["tool_calls"][log]
    assert holmes_io._same_json(selected.message, expected)
    follow = [*messages[:-1], selected.message]
    pending = dispatch_review.plan(follow)
    assert pending.items == tuple(n for n in original.items if n.summary["position"] not in selected.positions)
    assert [n.params for n in pending.items if n.params] == [FIXED]
    assert dispatch_draft.prepare(follow, projections_only=True) == dispatch_draft.Draft("unchanged")
    final = dispatch_draft.prepare(follow)
    assert final.positions == (log + 1,) and final.message == full.message
    assert messages == pristine


@pytest.mark.parametrize(
    "name,raw",
    [
        ("fetch_pod_logs", broken()),
        ("fetch_pod_logs", broken(FIXED, "start_time")),
        ("kubernetes_tabular_query", query_broken()),
        ("kubernetes_jq_query", query_broken("jq")),
    ],
)
def test_no_quote_corrections_even_on_supported_query_tools(name, raw):
    prefix = [_batch(_request(1, raw, name=name))]
    assert dispatch_draft.prepare(prefix).state == "ready"
    assert dispatch_draft.prepare(prefix, projections_only=True) == dispatch_draft.Draft("unchanged")


def test_does_not_repair_arguments_to_expose_a_suppressed_table_edit():
    prefix = _prefix([_service()], [_reduced(), _reduced()])
    prefix[-1]["tool_calls"][1]["function"]["arguments"] = query_broken()
    assert dispatch_draft.prepare(prefix).state == "held"
    assert dispatch_draft.prepare(prefix, projections_only=True) == dispatch_draft.Draft("unchanged")


@pytest.mark.parametrize("value", [None, 0, 1, "false", "true", [], {}])
def test_never_silently_fall_back_to_all_edits(value):
    prefix, _ = _mixed()
    assert dispatch_draft.prepare(prefix, projections_only=value) == dispatch_draft.Draft("invalid")


@pytest.mark.parametrize("change", ["removed", "message", "params", "numeric_type", "duplicate"])
def test_hold_if_a_recheck_changes_what_was_left_for_later(monkeypatch, change):
    messages, _ = _mixed()
    before = deepcopy(messages)
    plan = dispatch_review.plan

    def altered(prefix, **kwargs):
        review = plan(prefix, **kwargs)
        if prefix[-1] is messages[-1]:
            return review
        clipped = list(review.items)
        notice = clipped[-1]
        assert notice.params == FIXED
        if change == "removed":
            clipped.pop()
        elif change == "message":
            notice.summary["advice"] += "changed"
        elif change == "params":
            notice.params["limit"] += 1
        elif change == "numeric_type":
            notice.params["limit"] = float(notice.params["limit"])
        else:
            clipped.append(notice)
        return dispatch_review.Review(review.state, review.turn, review.batch_size, tuple(clipped))

    monkeypatch.setattr(dispatch_review, "plan", altered)
    assert dispatch_draft.prepare(messages, projections_only=True) == dispatch_draft.Draft("held")
    assert messages == before
