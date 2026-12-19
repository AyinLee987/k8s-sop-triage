"""Count the exact detached tool review messages without claiming provider usage."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_first_log_budget import _history
from test_drift_prefix_logs import _later
from test_drift_verified_prompt import _boundaries
from test_endpoint_query import ADDRESS, query

from scripts import drift_review_meter as meter
from triage import drift_self_review


def _len(text):
    return len(text.encode())


def _total(rows):
    return sum(_len(meter._wire(r)) for r in rows)


def test_actual_observer_rendering_prior_request_and_earliest_changed_reply():
    history = _history([query(ADDRESS), _later()], [_later()], [_time()], [_later()])
    history[3:5] = history[3:5][::-1]
    before = deepcopy(history)
    steps = _boundaries(history)
    next(steps)
    next(steps)
    actor, rows, _ = next(steps)
    compact = actor.prepare_first_log_review(rows, compacted=False, request_id="r")["messages"]
    seen = []
    data = meter.audit(history, lambda t: seen.append(t) or _len(t))
    assert history == before
    assert data["pages"] == 2
    edits = [i for i, m in enumerate(rows) if m != compact[i]]
    assert len(edits) == 2
    assert all(meter._wire(m) in seen for m in [*rows, *compact])
    assert data["full"] == _total(rows)
    assert data["short"] == _total(compact[:-1])
    assert data["replacement"] == sum(_total([compact[i]]) for i in edits)
    assert data["short_question"] == _total(compact[-1:]) > data["full_question"]
    assert data["full_question"] == _total([drift_self_review.first_question()])
    assert data["saved_cold"] == _total(rows) + data["full_question"] - _total(compact)
    assert data["common"] == _total(rows[: edits[0]])
    assert data["common"] + data["lost"] == _total(rows[:-2])
    assert data["prior_logs"] == data["replacement"]
    assert data["latest_logs"] == _total(rows[-1:])
    assert data["latest_requests"] == _total(rows[-2:-1])
    assert data["initial"] == _total(rows[:2])
    assert "fetch_pod_logs" not in json.dumps(data)


def test_scope_and_accounting_metadata_are_excluded_only_where_required():
    m = {"role": "user", "content": '{"token_count":4}中文', "token_count": 987, "other": {"token_count": 9}}
    assert meter._wire(m) == json.dumps(
        {k: m[k] for k in ("role", "content", "other")}, ensure_ascii=False, separators=(",", ":")
    )
    normal = _history([_later()], [_later()])
    assert meter.audit(normal, lambda t: pytest.fail()) is None
    history = _history([query(ADDRESS)], [_time()])
    data = meter.audit(history, _len)
    assert data["full"] == data["short"] == _total(history[:-1])
    assert data["short_question"] == data["full_question"]
    assert data["pages"] == data["saved_cold"] == data["lost"] == 0
    assert data["same_0"] == data["same_100"] == 1


def test_measured_boundary_can_disagree_with_projection_and_questions_are_separate():
    history = _history([_later()], [_time()])
    history[3]["token_count"] = 2 * meter._CAP
    n = len(history) - 1
    raw = meter._wire(history[3])

    def count(t):
        if t == meter._wire(history[0]):
            return meter._CAP - n + 1
        return 2 if t == raw else 1

    data = meter.audit(history, count)
    assert data["short"] == meter._CAP
    assert data["full"] == meter._CAP + 1
    assert data["short_fits"] == data["projected_fits"] == data["newly_fits"] == 1
    report = meter.aggregate([None, data, meter.audit(history, lambda t: meter._CAP)])
    assert report["no_first"] == 1 and report["within"]["cases"] == 0
    assert report["large"]["cases"] == 2 and report["large"]["projection_flip"] == 1
    assert report["large"]["over_without_old_tools"] == 1
    assert report["previously_over_after_edit"]["cases"] == 0
    history[2]["token_count"] = meter._CAP
    data = meter.audit(history, count)
    assert meter.aggregate([data])["previously_over_after_edit"]["projection_flip"] == 1


def test_cold_and_hypothetical_cache_savings_can_reverse_sign():
    prices = meter._prices(1000, 500, 30, 600)
    assert prices["saved_cold"] == 500
    assert [prices[f"saved_hundredths_{r}"] for r in meter._RATES] == [-10000, -4000, 20000, 50000]
    assert prices["dearer_10"] == prices["cheaper_50"] == 1
    assert meter._prices(1000, 700, 30, 600)["same_50"] == 1
    assert meter.aggregate([prices, prices])["within"]["saved_hundredths_0"] == -20000
    with pytest.raises(ValueError):
        meter._prices(1000, 500, 450, 600)
    with pytest.raises(ValueError):
        meter._prices(1000, 500, 510, 0)


@pytest.mark.parametrize("invalid", [None, False, 0, -1, 1.0])
def test_missing_or_invalid_measurements_do_not_look_free(invalid):
    history = _history([_later()], [_time()])
    with pytest.raises(ValueError):
        meter.audit(history, lambda t: invalid)
    del history[2]["token_count"]
    with pytest.raises(ValueError):
        meter.audit(history, _len)
