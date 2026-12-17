"""Only synthetic records. Preview eligibility cannot depend on an eventual diagnostic."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from dataclasses import replace

import pytest
from test_endpoint_dispatch import FIRST, SECOND
from test_endpoint_query import BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import first_address_audit as audit


def _frozen(raw):
    before = deepcopy(raw)
    counts, limits = Counter(), Counter()
    rows = audit._freeze(iter(raw["messages"]), counts, limits)
    assert raw == before
    return rows, counts, limits


def _score(raw, rows):
    results = {choice: Counter() for _, _, _, choice in rows}
    audit._score(raw, raw["messages"], rows, results)
    return results


def test_actual_error_and_empty_filter_get_same_initial_decision():
    confirmed = _raw([query(FIRST, err=BAD_IP)])
    empty = _raw([query(FIRST)])
    rows, counts, limits = _frozen(confirmed)
    assert (rows, counts, limits) == _frozen(empty)
    assert not limits and counts["changed_batches"] == counts["added_preview"] == 1
    assert _score(confirmed, rows) == {"added_preview": {"exact": 1}}
    assert _score(empty, rows) == {"added_preview": {"untested_address": 1}}


def test_originally_failed_request_remains_in_historical_context():
    raw = _raw([query(FIRST, err=BAD_IP)], [query(SECOND, err=BAD_IP)])
    raw["tool_calls"].reverse()
    rows, counts, _ = _frozen(raw)
    assert counts["prior_preview"] == counts["added_preview"] == 1
    assert [r[-1] for r in rows] == ["added_preview", "prior_preview"]
    assert _score(raw, rows) == {"prior_preview": {"exact": 1}, "added_preview": {"exact": 1}}


def test_parallel_ambiguity_and_readiness_are_overlapping_vetoes():
    raw = _raw([query(IP, err=BAD_IP), query(SECOND)])
    rows, counts, limits = _frozen(raw)
    assert counts["review_only"] == limits["other_or_unclear_request"] == 2
    assert limits["misleading_ready"] == limits["no_single_edit"] == 1
    assert _score(raw, rows) == {"review_only": {"exact": 1, "untested_address": 1}}


@pytest.mark.parametrize("damage", ["id", "body", "role", "alias", "extra"])
def test_no_subset_selected_when_scoring_fails(damage):
    raw = _raw([query(SECOND, err=BAD_IP)])
    rows, *_ = _frozen(raw)
    call = raw["tool_calls"][0]
    if damage == "id":
        call["tool_call_id"] = "wrong"
    elif damage == "body":
        call["result"]["data"] += " "
    elif damage == "role":
        call["result"]["role"] = "assistant"
    elif damage == "alias":
        call["arguments"] = {}
    else:
        raw["tool_calls"].append(deepcopy(call))
    with pytest.raises(ValueError):
        _score(raw, rows)


def test_hidden_sibling_changes_are_detected(monkeypatch):
    raw = _raw([query(SECOND, err=BAD_IP)])
    original = audit.first_address_draft.prepare

    def change(*args, **kwargs):
        draft = original(*args, **kwargs)
        return replace(draft, message={**draft.message, "metadata": "unexpected"})

    monkeypatch.setattr(audit.first_address_draft, "prepare", change)
    with pytest.raises(ValueError):
        _frozen(raw)


def test_cohort_freezes_before_receipt_scoring_and_exports_counts_only(tmp_path, monkeypatch, capsys):
    paths = audit.trajectory_cost.FILES[:2]
    monkeypatch.setattr(audit.trajectory_cost, "FILES", paths)
    monkeypatch.setattr(audit.trajectory_cost, "DEFAULT", tmp_path)
    for path in paths:
        (tmp_path / path).write_text(json.dumps(_raw([query(SECOND, err=BAD_IP)])), encoding="utf8")
    order = []
    freeze, score = audit._freeze, audit._score

    def observe(*args):
        order.append("freeze")
        return freeze(*args)

    def check(*args):
        order.append("score")
        return score(*args)

    monkeypatch.setattr(audit, "_freeze", observe)
    monkeypatch.setattr(audit, "_score", check)
    audit.main()
    out = capsys.readouterr().out
    assert order == ["freeze", "freeze", "score", "score"]
    obj = json.loads(out)
    assert obj["counts"]["added_preview"] == 2
    assert not obj["historical_edits_executed"]
    assert all(word not in out for word in ("jq_expr", "addresses", "tool_call_id", "Cannot index", paths[0]))
