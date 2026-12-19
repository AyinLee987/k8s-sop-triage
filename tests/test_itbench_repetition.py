"""Causal prefix checks with synthetic events. No model or actual tool execution."""

import pytest
from test_itbench_arguments import _reject
from test_itbench_receipt_edges import _call, _reply, _turn, _user
from test_itbench_receipts import _install

from scripts import itbench_receipts as base
from scripts import itbench_repetition as rep


def _eof(cid):
    return _reject(cid, error="EOF while parsing a value", col=0)


def _prefix():
    return [_user(), _turn(), _call("sensitive", ""), _eof("sensitive"), _turn()]


@pytest.mark.parametrize(
    "suffix,outcome",
    [
        ([_eof("b")], "verified"),
        ([_reply("b", 0)], "conflicting_exit"),
        ([_reply("b", 1)], "conflicting_exit"),
        ([], "unverified"),
        ([_user(), _eof("b")], "unverified"),
        ([_eof("b"), _eof("b")], "unverified"),
        ([_eof("b"), _call("sensitive")], "unverified"),
        ([_eof("b"), _call("b")], "unverified"),
    ],
)
def test_suffix_never_changes_a_warning(suffix, outcome):
    draft = _call("b", "")
    expected = {
        "issued": 2,
        "line": 6,
        "prior": [{"issued": 1, "receipt": 4}],
        "reason": "repeated_blank_shell",
    }
    assert rep.before_dispatch(iter(_prefix()), draft) == expected
    report = rep.scan([*_prefix(), draft, *suffix])
    assert report["positions"] == [{**expected, "length": 2}]
    assert report["counts"][outcome] == report["counts"]["warn_at_2"] == 1
    assert "sensitive" not in str(report)


@pytest.mark.parametrize("raw", [None, False, " ", "{}", "[]", "{", '{"command":[]}'])
def test_only_exact_empty_draft(raw):
    assert rep.before_dispatch(_prefix(), _call("b", raw)) is None


@pytest.mark.parametrize(
    "damage",
    [
        "other_tool",
        "partial",
        "missing_id",
        "reused_id",
        "already_replied",
        "boundary",
        "old_context",
        "prior_sibling",
        "orphan",
        "not_rejected",
        "id_repeat",
    ],
)
def test_unrelated_incomplete_parallel_or_ambiguous_input_stays_quiet(damage):
    prefix = _prefix()
    draft = _call("b", "")
    if damage == "other_tool":
        draft["payload"]["name"] = "shell_command"
    elif damage == "partial":
        draft["type"] = "response.output_item.added"
    elif damage == "missing_id":
        del draft["payload"]["call_id"]
    elif damage == "reused_id":
        draft["payload"]["call_id"] = "sensitive"
    elif damage == "already_replied":
        prefix.append(_eof("b"))
    elif damage == "boundary":
        prefix.extend([_user(), _turn()])
    elif damage == "old_context":
        prefix.pop()
    elif damage == "prior_sibling":
        prefix.insert(4, _call("x"))
    elif damage == "orphan":
        del prefix[3]
    elif damage == "not_rejected":
        prefix[3] = _reply("sensitive", metadata=False)
    elif damage == "id_repeat":
        prefix.append(_eof("sensitive"))
    assert not rep.before_dispatch(prefix, draft)


@pytest.mark.parametrize("n", [2, 3, 4, 5, 6, 11])
def test_one_notice_per_streak_and_label_the_end(n):
    events = [_user()]
    for i in range(n):
        events.extend([_turn(), _call(str(i), ""), _eof(str(i))])
    events.extend([_turn(), _call("c"), _reply("c", 1)])
    report = rep.scan(iter(events))
    counts = report["counts"]
    assert counts["expected"] == counts["drafts"] == counts["verified"] == n - 1
    assert counts["warn_at_2"] == counts["runs"] == counts["end_nonzero"] == 1
    assert counts["warn_at_5"] == int(n >= 5)
    assert counts["missed"] == 0
    assert [h["length"] for h in report["positions"]] == list(range(2, n + 1))


def test_parallel_evidence_has_one_draft_and_no_repeat_within_a_batch():
    report = rep.scan(
        [
            _user(),
            _turn(),
            _call("a", ""),
            _call("b", ""),
            _eof("b"),
            _eof("a"),
            _turn(),
            _call("c", ""),
            _eof("c"),
            _user(),
        ]
    )
    [row] = report["positions"]
    assert row["prior"] == [{"issued": 1, "receipt": 6}, {"issued": 2, "receipt": 5}]
    assert row["length"] == 2
    assert report["counts"]["end_boundary"] == report["counts"]["warn_at_2"] == 1


def test_unrelated_shell_starts_a_new_streak():
    events = [
        *_prefix(),
        _call("b", ""),
        _eof("b"),
        _turn(),
        _call("c"),
        _reply("c"),
        _turn(),
        _call("d", ""),
        _eof("d"),
        _turn(),
        _call("e", ""),
        _eof("e"),
    ]
    result = rep.scan(events)
    assert [h["issued"] for h in result["positions"]] == [2, 5]
    assert result["counts"]["warn_at_2"] == result["counts"]["runs_2"] == 2


def test_mock_tree_aggregates_counts_only(monkeypatch):
    _install(monkeypatch)
    result = base.collect(pilot=True, analyze=rep.scan)
    assert result["groups"]["pilot"]["drafts"] == 0
    assert "positions" not in result and "sensitive" not in str(result)
