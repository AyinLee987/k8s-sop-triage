"""Historical archive positions must not become issued calls when relating page evidence."""

import json
from copy import deepcopy

import pytest
from test_log_relaxation_followup import pair

from scripts import drift_relaxed_rows as trial
from triage import log_preview


@pytest.mark.parametrize("post", [True, False])
def test_stable_positions_and_counts_across_archive_permutation(post):
    raw = pair(post=post)
    original = deepcopy(raw)
    (row,) = trial.audit(raw["messages"], raw["tool_calls"])
    assert raw == original
    (other,) = trial.audit(raw["messages"], raw["tool_calls"][::-1])
    assert row == {**other, "prior_archive": 1, "archive": 2}
    assert other["prior_archive"] == 2 and other["archive"] == 1
    assert (other["prior_issued"], other["issued"], other["visible_from"]) == (1, 2, 3)
    assert other["only_removal"]
    assert other.get("would_hide") == (10 if post else None)
    for marker in ("frontend-", "private", "tool_call_id", "2026-"):
        assert marker not in json.dumps(row)


def test_ordinal_collision_cannot_turn_into_a_link():
    row = {"archive": 14, "issued": 15, "visible_from": 8, "shown": 40}
    later = {"issued": 16, "turn": 8, "source": {"issued": 14, "visible_from": 8, "line": 33}}
    assert trial._references(row, [later], {33}) == {"links": [], "ordinal_collisions": [16]}
    later["source"]["issued"] = 15
    assert trial._references(row, [later], {33}) == {
        "links": [{"issued": 16, "turn": 8, "line": 33, "would_hide": True}],
        "ordinal_collisions": [],
    }
    later["turn"] = 7
    with pytest.raises(ValueError):
        trial._references(row, [later], set())


@pytest.mark.parametrize("condition", ["null", "a|B", "ZZZ", "a.*", "[abc]"])
def test_never_match_the_container_label_or_evaluate_an_untrusted_pattern(condition, monkeypatch):
    old = {"filter": condition, "exclude_filter": None}
    new = {"filter": None, "exclude_filter": None, "pod_name": "frontend-1"}
    body = "null: a\nnull: B\nnull: xxx"
    monkeypatch.setattr(log_preview, "split_output", lambda s: (s, "footer"))
    counts = {"multiple_containers": True, "shown": 3}
    result = trial._removed(old, new, body, counts)
    if condition in ("a.*", "[abc]"):
        assert result is None
    else:
        assert result == ({3} if condition == "a|B" else {1, 2, 3})
    assert trial._removed(old, new, body, {**counts, "shown": 4}) is None
    assert trial._removed(old, new, body.replace("null: a", "bad prefix: a"), counts) is None
    assert trial._removed(old, {**new, "filter": "ZZZ"}, body, counts) is None


def test_changed_receipt_cannot_supply_the_counterfactual():
    raw = pair()
    raw["tool_calls"][1]["result"]["data"] += "extra"
    with pytest.raises(ValueError):
        trial.audit(raw["messages"], raw["tool_calls"])


def test_review_table_distinguishes_archive_collisions_from_verified_references():
    h = pair()
    (row,) = trial.audit(h["messages"], h["tool_calls"][::-1])
    row["ordinal_collisions"] = [5, 7]
    report = {
        "counts": {"contrasts": 1, "ordinal_collisions": 2, "positions_differ": 1},
        "records": {"trial": [row]},
    }
    text = trial.render(report)
    assert "| trial | #1（归档 #2） | 2 | 2 | #2（归档 #1） | 3 | 只撤文本条件 | 10 / 10 |" in text
    assert "#5、#7 引用发出 #1" in text and "可能误连 2 次" in text
    row["would_hide"] = None
    assert "只撤文本条件 | 无法核实" in trial.render(report)
    row["shown"] = 0
    assert "只撤文本条件 | 仍为空" in trial.render(report)
    assert trial._label(2, 2) == "#2"
