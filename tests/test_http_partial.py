"""Synthetic isolation checks for incomplete or contradictory journey exports."""

from copy import deepcopy
from dataclasses import replace

import pytest
from test_http_links import token
from test_journey_trace import fixture

from experiments.business.journey_trace import Responses
from triage.http_check import Disagreement, verify
from triage.http_links import Hop
from triage.http_partial import Finding, review

VIEW = ("view", "direct_get")
ORDER = ("checkout", "redirect_get")
CONFLICT = Finding("conflict", "independent")
UNKNOWN = Finding("unresolved", "independent")


def batch(*specs):
    raw, spans, logs = fixture(*specs)
    responses = Responses(raw, logs)
    by_span = {row[0]: row for row in responses.references}
    front = [by_span[s["span_id"]] for s in spans]
    return [r["requests"] for r in raw], spans, responses.receipts, front


def test_complete_batch_equals_joint_verification_without_export_order_or_identity_leak():
    tasks, spans, receipts, front = batch(
        VIEW, ORDER, ("add", "direct_post"), ("checkout", None)
    )
    spans = spans[1::2] + spans[::2]
    args = tasks, spans, receipts, front[::-1]
    saved = deepcopy(args)
    findings = review(*args)
    assert args == saved
    assert findings == tuple(
        Finding("consistent", None, group) for group in verify(*args)
    )
    for span, key, _ in front:
        assert span not in repr(findings) and key not in repr(findings)
    for task in tasks:
        for row in task:
            assert row["trace_id"] not in repr(findings)
            assert row["parent_span_id"] not in repr(findings)


@pytest.mark.parametrize("channel", ["spans", "frontend", "receipts"])
def test_every_nonempty_subset_missing_from_one_channel_only(channel):
    # Both 302 and redirected GET use the same parent. A surviving second
    # receipt is valid even if the original first receipt went missing.
    original = batch(ORDER, VIEW, ("add", "direct_post"))
    for mask in range(1, 16):
        tasks, spans, receipts, front = deepcopy(original)
        for i in reversed(range(4)):
            if not mask & (1 << i):
                continue
            if channel == "receipts":
                op, pos = [(0, 0), (1, 0), (1, 1), (2, 0)][i]
                receipts[0][op].pop(pos)
            else:
                (spans if channel == "spans" else front).pop(i)
        spans = spans[1::2] + spans[::2]
        front.reverse()
        with pytest.raises(ValueError):
            verify(tasks, spans, receipts, front)
        lost, *kept = review(tasks, spans, receipts, front)
        assert lost == Finding("gap", channel)

        # Recheck the intact tasks together, converting local offsets back
        # to their original positions in the interleaved OTLP export.
        intact = {row["span_id"] for row in original[1][4:]}
        positions = [i for i, s in enumerate(spans) if s["span_id"] in intact]
        checked = verify(
            tasks[1:],
            [spans[i] for i in positions],
            receipts[1:],
            [f for f in front if f[0] in intact],
        )
        for result, group in zip(kept, checked, strict=True):
            requests = tuple(
                replace(r, indices=tuple(positions[i] for i in r.indices))
                for r in group
            )
            assert result == Finding("consistent", None, requests)


def test_redirect_positions_include_the_quarantined_task_in_the_numbering():
    tasks, spans, receipts, front = batch(VIEW, ORDER)
    spans = [spans[i] for i in (3, 4, 0, 2, 1)]
    first, second = review(tasks, spans, receipts, front[1:][::-1])
    assert first == Finding("gap", "frontend")
    assert [req.indices for req in second.requests] == [(4,), (3, 0), (1,)]
    assert second.requests[1].failure == "redirect_get"


def test_equal_export_counts_can_hide_three_disjoint_gaps():
    tasks, spans, receipts, front = batch(VIEW, VIEW, VIEW, VIEW)
    spans.pop(0)
    front.pop(1)
    receipts[2][0].clear()
    a, b, c, d = review(tasks, spans, receipts, front)
    assert (a, b, c) == tuple(
        Finding("gap", name) for name in ("spans", "frontend", "receipts")
    )
    assert d.state == "consistent" and d.requests[0].indices == (2,)


def test_individually_complete_projections_can_disagree_inside_a_single_task():
    tasks, spans, receipts, front = batch(ORDER, VIEW)
    front[1], front[2] = (front[2][0], *front[1][1:]), (front[1][0], *front[2][1:])
    with pytest.raises(Disagreement):
        verify(tasks, spans, receipts, front)
    first, second = review(tasks, spans, receipts, front)
    assert first == UNKNOWN
    assert second.state == "consistent"


def test_retry_bridges_three_owners_by_different_fields_and_leaves_fourth_intact():
    tasks, spans, receipts, front = batch(VIEW, VIEW, VIEW, VIEW)
    retry = dict(
        spans[1], span_id=token("retry"), parent_span_id=spans[0]["parent_span_id"]
    )
    spans.append(retry)
    front.append((retry["span_id"], *front[2][1:]))
    # Matching on both trace AND parent would discard the bridge and
    # accept all four. The frontend half also implicates the third task.
    assert len(verify(tasks, spans[:-1], receipts, front[:-1])) == 4
    for order in (spans, spans[::-1]):
        a, b, c, d = review(tasks, order, receipts, front[::-1])
        assert a == b == c == CONFLICT
        assert d.state == "consistent"
        assert d.requests[0].indices == (order.index(spans[3]),)


@pytest.mark.parametrize(
    "fault", ["parent_span_id", "trace_id", "extra_front", "span", "receipt"]
)
def test_one_shared_identifier_quarantines_both_owners(fault):
    tasks, spans, receipts, front = batch(VIEW, VIEW, VIEW)
    if fault in ("trace_id", "parent_span_id"):
        spans[1][fault] = spans[0][fault]
    elif fault == "extra_front":
        front.append((front[0][0], *front[1][1:]))
    elif fault == "span":
        spans[1]["span_id"] = spans[0]["span_id"]
        front[1] = (front[0][0], *front[1][1:])
        # Even a full per-task check on both paths misses this collision.
        for i in (0, 1):
            verify([tasks[i]], [spans[i]], [receipts[i]], [front[i]])
    else:
        receipts[1][0][0] = receipts[0][0][0]
    with pytest.raises(ValueError):
        verify(tasks, spans, receipts, front)
    a, b, c = review(tasks, spans, receipts, front)
    assert a == b == CONFLICT
    assert c.state == "consistent" and c.requests[0].indices == (2,)


@pytest.mark.parametrize("kind", ["span", "frontend", "pair"])
def test_ownerless_component_rejects_even_if_its_two_projections_agree(kind):
    tasks, spans, receipts, front = batch(VIEW, VIEW)
    if kind == "span":
        front.pop()
    elif kind == "frontend":
        spans.pop()
    with pytest.raises(ValueError):
        review(tasks[:1], spans, receipts[:1], front)


def test_missing_both_exports_is_locally_unresolved_even_without_any_receipts():
    tasks, spans, receipts, front = batch(VIEW, VIEW)
    receipts[0][0].clear()
    first, second = review(tasks, spans[1:], receipts, front[1:])
    assert first == UNKNOWN
    assert second.state == "consistent"


@pytest.mark.parametrize("channel", ["spans", "frontend", "receipts", "retry"])
def test_duplicate_record_or_new_attempt_is_never_silently_discarded(channel):
    tasks, spans, receipts, front = batch(ORDER, VIEW)
    if channel == "spans":
        spans.append(dict(spans[1]))
    elif channel == "frontend":
        front.append(front[1])
    elif channel == "receipts":
        receipts[0][1].append(receipts[0][1][0])
    else:
        spans.append(dict(spans[1], span_id=token("second POST")))
    first, second = review(tasks, spans, receipts, front)
    assert first == UNKNOWN
    assert second.state == "consistent"


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_parent",
        "bad_time",
        "bad_hop",
        "wrong_key",
        "reversed",
        "duplicate",
        "two_sources",
    ],
)
def test_missing_rows_plus_contradiction_do_not_suggest_one_refetch(fault):
    tasks, spans, receipts, front = batch(ORDER, VIEW)
    if fault == "wrong_parent":
        spans[1]["parent_span_id"] = spans[0]["parent_span_id"]
        spans.pop(3)
    elif fault == "bad_time":
        spans[2]["start_ns"] = spans[0]["start_ns"]
        spans.pop(1)
    elif fault == "bad_hop":
        front[1] = (*front[1][:2], Hop("POST", "/cart", 500))
        front.pop(3)
    elif fault == "wrong_key":
        receipts[0][1] = [receipts[0][0].pop()]
    elif fault == "reversed":
        receipts[0][1].reverse()
        receipts[0][2].clear()
    elif fault == "duplicate":
        front[0] = front[1]
        front.pop(3)
    else:
        spans.pop(0)
        front.pop(0)
    first, second = review(tasks, spans, receipts, front)
    assert first == UNKNOWN
    assert second.state == "consistent"


def test_cross_role_digest_collision_is_stricter_than_the_two_independent_joins():
    tasks, spans, receipts, front = batch(VIEW, VIEW)
    key = spans[1]["parent_span_id"]
    receipts[0][0][0] = key
    front[0] = (front[0][0], key, front[0][2])
    verify(tasks, spans, receipts, front)
    with pytest.raises(ValueError):
        review(tasks, spans, receipts, front)


@pytest.mark.parametrize(
    "fault", ["task", "operation", "slot", "digest", "shape", "span", "extra", "limit"]
)
def test_unscoped_input_refused_before_any_partial_result(fault):
    tasks, spans, receipts, front = batch(ORDER, VIEW)
    if fault == "task":
        receipts.pop()
    elif fault == "operation":
        receipts[0].pop()
    elif fault == "slot":
        receipts[0][0] = None
    elif fault == "digest":
        receipts[0][0][0] = []
    elif fault == "shape":
        front[0] = list(front[0])
    elif fault == "span":
        spans[0]["span_id"] = "0" * 64
    elif fault == "extra":
        spans[0]["unexpected"] = "private"
    else:
        front = [front[0]] * 4097
    with pytest.raises(ValueError) as error:
        review(tasks, spans, receipts, front)
    assert "private" not in str(error.value)
    assert spans[0]["trace_id"] not in str(error.value)


def test_coordinated_swap_of_indistinguishable_requests_requires_an_external_oracle():
    tasks, spans, receipts, front = batch(VIEW, VIEW)
    for field in ("trace_id", "parent_span_id"):
        spans[0][field], spans[1][field] = spans[1][field], spans[0][field]
    assert review(tasks, spans, receipts, front) == (CONFLICT, CONFLICT)
    front = [(front[0][0], *front[1][1:]), (front[1][0], *front[0][1:])]
    first, second = review(tasks, spans, receipts, front)
    assert first.state == second.state == "consistent"
    assert first.requests[0].indices == (1,)
    assert second.requests[0].indices == (0,)
