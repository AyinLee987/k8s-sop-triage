"""Require the old location after removing just the optional appended guidance."""

from copy import deepcopy

import pytest
from test_drift_guidance import _get, _mixed

from scripts import cart_stream_dispatch as loop
from scripts import drift_guidance_replay as audit
from scripts import drift_prompt_replay as baseline
from triage import decision_drift, drift_guidance, holmes_io


def _case():
    actor, rows, base = _mixed()
    actual = _get(actor, rows, 1024)
    numbers = {v["id"]: n for n, v in enumerate(rows[2]["tool_calls"], 1)}
    history = [*rows, {"role": "assistant", "content": "synthetic"}]
    report = decision_drift.locate(history, compacted=False)
    plan = audit._expected(history, report)
    expected = baseline._plan(report, verified=True)
    return rows, base, actual, numbers, plan[2], expected[2]


def test_first_ties_count_only_if_their_own_positions_were_reached():
    rows, _, _, _, additions, _ = _case()
    report = decision_drift.locate([*rows, {"role": "assistant", "content": "synthetic"}], compacted=False)
    edits = [{"changes": [{"issued": 1}, {"issued": 2}, {"issued": 4}]}]
    result = audit._first_stats(report, edits, {2: {2: additions[2]}, 3: {4: additions[1]}})
    assert result == {"runs": 1, "actions": 2, "with_guidance": 1, "any_guidance": 1, "all_guided": 0}
    with pytest.raises(ValueError):
        audit._first_stats(report, [{"changes": [{"issued": 1}]}], {})


def test_full_suffix_then_original_location_on_reverse_arrival_and_missing_counters():
    rows, base, actual, numbers, additions, plan = _case()
    before = deepcopy(actual)
    clean, hits, size = audit._strip(rows, actual, numbers, additions)
    assert holmes_io._same_json(clean, base) and before == actual
    assert hits[1][0] == "confirm_revision_query" and hits[2][0] == "confirm_all_ports"
    old = baseline._verify_input(rows, clean, numbers, plan)
    assert size == sum(v["added_bytes"] for v in old) + sum(n for _, n in hits.values()) <= 1024


@pytest.mark.parametrize(
    "bad", ["lost", "forged", "peer", "oversize", "twice", "id", "old", "metric", "moved"]
)
def test_a_changed_reply_or_message_cannot_pass_the_two_part_verification(bad):
    rows, base, actual, numbers, additions, plan = _case()
    if bad == "lost":
        actual[-1] = base[-1]
    if bad == "forged":
        actual[-1]["content"] += "private"
    if bad == "peer":
        actual[-1]["content"], actual[-2]["content"] = actual[-2]["content"], actual[-1]["content"]
    if bad == "oversize":
        actual[-1]["content"] = actual[-1]["content"].replace(
            drift_guidance._MARK, "X" * 1025 + drift_guidance._MARK
        )
    if bad == "twice":
        actual[-1]["content"] += actual[-1]["content"][len(base[-1]["content"]) :]
    if bad == "id":
        actual[-1]["tool_call_id"] = actual[-2]["tool_call_id"]
    if bad == "old":
        actual[-1]["content"] = actual[-1]["content"].replace("第 1 轮", "第 9 轮")
    if bad == "metric":
        actual[-1]["token_count"] = 22
    if bad == "moved":
        actual[2]["content"] = "private"
    with pytest.raises(ValueError):
        clean, _, _ = audit._strip(rows, actual, numbers, additions)
        baseline._verify_input(rows, clean, numbers, plan)


@pytest.mark.parametrize("flag,verified", [(1, True), ("yes", True), (True, False)])
def test_compile_rejects_implicit_or_invalid_modes(monkeypatch, flag, verified):
    monkeypatch.setattr(loop.overlay, "checked", lambda *a, **kw: "")
    with pytest.raises(ValueError):
        loop._compile(None, True, shadow=True, verified_prompt=verified, repair_guidance=flag)
