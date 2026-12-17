"""Synthetic messages only. No archived log calls or dispatch."""

import json
from collections import Counter
from copy import deepcopy
from dataclasses import replace

import pytest
from test_log_arguments import FIXED, LOG, SECRET, broken, trace
from test_log_recheck import _history, _row

from scripts import log_correction_audit as audit


def _frozen(raw):
    original = deepcopy(raw)
    messages = audit.holmes_io.evidence_history(raw)
    counts = Counter()
    rows = audit._freeze(iter(messages), counts)
    assert raw == original
    return rows, counts


def _results(raw, rows):
    outcomes = {group: Counter() for _, group in rows}
    audit._score(raw, audit.holmes_io.evidence_history(raw), rows, outcomes)
    return outcomes


@pytest.mark.parametrize("repeat", ["exact_later", "omitted_null_later", "no_match_later"])
def test_future_query_does_not_decide_eligibility(repeat):
    actual = dict(FIXED)
    if repeat == "omitted_null_later":
        assert actual.pop("exclude_filter") is None
    if repeat == "no_match_later":
        actual["filter"] = "unrelated"
    raw = trace(later=[("success", actual, LOG)])
    rows, counts = _frozen(raw)
    assert rows == [(1, "singleton")] and counts["with_candidate"] == 1
    assert counts["calls"] == counts["log_calls"] == 2
    raw["tool_calls"].reverse()
    output = _results(raw, rows)["singleton"]
    assert output[repeat] == output["verified_error"] == 1
    assert output["later_page_unverified"] == int(repeat != "no_match_later")


@pytest.mark.parametrize("style", ["nonempty", "empty", "repeat_text"])
@pytest.mark.parametrize("compact", [False, True])
def test_later_page_uses_actual_echo_and_excludes_same_batch(style, compact):
    first = _row()
    later = _row(style, compact=compact)
    messages = _history([first, first], [later], reverse=True)
    replies = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    pair = audit._overlap(messages, 1, first[0], replies)
    assert pair == {"omitted_null_later" if compact else "exact_later": 1, "later_page_" + style: 1}
    assert audit._overlap(messages[:3], 1, first[0], replies) == {"no_match_later": 1}


@pytest.mark.parametrize(
    "peer,group", [({"filter": "other"}, "with_peer"), (FIXED, "held"), ("[]", "held"), ("bad", "held")]
)
def test_nonisolated_or_unparseable_peer_is_vetoed(peer, group):
    raw = trace(later=[("success", peer, LOG)], same_turn=True)
    rows, counts = _frozen(raw)
    assert rows == [(1, group)] and counts["with_candidate"] == int(group == "with_peer")


def test_budget_is_per_investigation_and_empty_value_does_not_count():
    raw = trace(
        broken(replacement=""),
        later=[("error", broken(), LOG), ("error", broken({**FIXED, "filter": "another"}), LOG)],
    )
    for message in raw["messages"]:
        if message["role"] == "tool":
            message["name"] = "fetch_pod_logs"
    rows, counts = _frozen(raw)
    assert rows == [(1, "missing_value"), (2, "singleton"), (3, "past_first")]
    assert counts["defects"] == 3 and counts["with_candidate"] == 1


@pytest.mark.parametrize("change", ["body", "id", "duplicate"])
def test_original_receipt_verification_is_separate(change):
    raw = trace()
    rows, _ = _frozen(raw)
    if change == "body":
        raw["messages"][1]["content"] = "placeholder"
        assert _results(raw, rows)["singleton"]["unverified"] == 1
        return
    if change == "id":
        raw["tool_calls"][0]["tool_call_id"] = "unknown"
    else:
        raw["tool_calls"].append(deepcopy(raw["tool_calls"][0]))
    with pytest.raises(ValueError):
        _results(raw, rows)


def test_unrelated_change_in_candidate_fails_the_audit(monkeypatch):
    original = audit.dispatch_draft.prepare

    def tamper(*args, **kwargs):
        draft = original(*args, **kwargs)
        return replace(draft, message={**draft.message, "other": "extra"})

    monkeypatch.setattr(audit.dispatch_draft, "prepare", tamper)
    with pytest.raises(ValueError):
        _frozen(trace())


def test_cohort_decisions_before_scoring_and_counts_only(tmp_path, monkeypatch, capsys):
    names = audit.trajectory_cost.FILES[:2]
    monkeypatch.setattr(audit.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(audit.trajectory_cost, "FILES", names)
    for name in names:
        (tmp_path / name).write_text(json.dumps(trace()), encoding="utf8")
    order = []
    freeze, score = audit._freeze, audit._score

    def before(*args):
        order.append("freeze")
        return freeze(*args)

    def after(*args):
        order.append("score")
        return score(*args)

    monkeypatch.setattr(audit, "_freeze", before)
    monkeypatch.setattr(audit, "_score", after)
    audit.main()
    assert order == ["freeze", "freeze", "score", "score"]
    displayed = capsys.readouterr().out
    summary = json.loads(displayed)
    assert summary["counts"]["singleton"] == summary["original_outcomes"]["singleton"]["verified_error"] == 2
    assert summary["wire_only"] and not summary["historical_edits_executed"]
    assert not any(token in displayed for token in (SECRET, "tool_call_id", names[0], "boutique", "namespace"))
