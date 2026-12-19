"""Check local evidence *before* counting a detached batch as feasible."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_first_log_budget import _history
from test_drift_prefix_logs import _later
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_table_columns import _table

from scripts import drift_batch_meter as meter
from scripts.drift_review_meter import _wire
from triage import decision_drift, drift_batch_review


def _meta():
    return _table("endpointslices", "KEY:.metadata.labels.kubernetes.io/service-name", count=1)


def test_silent_path_and_reply_only_peer_kept_in_reverse_order():
    history = _history([_later(), query(ADDRESS)], [_meta(), query(IP, err=BAD_IP)])
    history[-3:-1] = reversed(history[-3:-1])
    original = deepcopy(history)
    actions, state, cut = drift_batch_review._check(history[:-1])
    assert state == "equivalent" and cut == (2, 5)
    assert [(a["issued"], a["verified_by"]) for a in actions] == [(3, "draft"), (4, "reply")]
    data = meter.audit(history, len)
    assert history == original
    assert data["actions"] == data["first_actions"] == 2
    assert data["current"] == sum(len(_wire(m)) for m in history[:2] + history[5:-1])
    assert data["question"] == len(_wire(drift_batch_review._question()))
    assert data["full"] > data["logs"] > data["current"]
    assert data["saved_cold"] == data["lost"] and data["same_0"] == 1


def test_repeated_address_error_cannot_be_reclassified_after_cut():
    history = _history([query(IP, err=BAD_IP)], [_later()], [query(IP, err=BAD_IP)])
    actions, state, cut = drift_batch_review._check(history[:-1])
    assert state == "prior_evidence" and cut is None
    assert actions[0]["prior"] == [1] and actions[0]["verified_by"] == "draft"
    result = meter.audit(history, len)
    assert result["first_intact"] == result["batch_prior_evidence"] == result["held_actions"] == 1
    assert result["current"] == result["full"] and not result["gained"]


def test_no_alert_is_not_a_first_review():
    result = meter.audit(_history([_later()], [query(ADDRESS)]), lambda _: pytest.fail())
    assert result["batch_equivalent"] == result["batch_intact"] == 1 and not result["reviews"]


def test_intervening_user_message_is_not_removed():
    rows = _history([query(ADDRESS)], [_time()])[:-1]
    rows.insert(4, {"role": "user", "content": "scope changed"})
    with pytest.raises(ValueError):
        drift_batch_review._check(rows)


def test_missing_receipt():
    rows = _history([_later()], [_time(), query(ADDRESS)])[:-2]
    with pytest.raises(ValueError):
        drift_batch_review._check(rows)


@pytest.mark.parametrize("mutation", ["issued", "verified_from", "kind", "metadata", "verified_by"])
def test_changed_reason_or_evidence_despite_equal_count(monkeypatch, mutation):
    rows = _history([_later()], [_meta()])[:-1]
    read = decision_drift._completed_actions

    def changed(h, t):
        actual = read(h, t)
        if t == 1:
            actual[0][mutation] = None
        return actual

    monkeypatch.setattr(decision_drift, "_completed_actions", changed)
    assert drift_batch_review._check(rows)[1:] == ("changed", None)


def test_history_budget_and_extra_question_are_separate():
    history = _history([query(ADDRESS)], [_meta()])

    def count(txt):
        return 65533 if txt == _wire(history[0]) else 1

    result = meter.audit(history, count)
    assert result["current"] == 65536 and result["gained"] == result["current_fits"] == 1
    assert not result["fits_with_question"]
