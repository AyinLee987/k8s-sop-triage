"""Synthetic page prefixes. No archived answers, grade labels or tool execution."""

import json
from dataclasses import replace

import pytest
from test_frontend_preview import PARAMS, _complete, _error, _filler, _render

from triage import frontend_history as history
from triage import frontend_preview, log_preview

REQ = "private-request"
ERROR, DONE = _error(REQ), _complete(REQ, 500, 5)


def _reply(call, visible, *rows, pod=PARAMS["pod_name"]):
    body = _render(rows)
    preview = frontend_preview.select(body, {**PARAMS, "pod_name": pod}, 2)
    return history.Reply(call, visible, "boutique/" + pod, pod, body, preview)


def _hidden(call, visible):
    rows = _filler()
    rows[30] = _complete(REQ)
    reply = _reply(call, visible, *rows)
    assert 30 not in reply.preview.indexes
    return reply


@pytest.mark.parametrize("first", ["normal", "failure", "parallel"])
def test_restore_only_when_the_contradiction_becomes_visible(first):
    normal = _hidden(7, 4 if first == "failure" else 2)
    failure = _reply(3, 4 if first == "normal" else 2, ERROR, DONE)
    replies = [normal, failure]
    trigger = max(r.visible_from for r in replies)
    rows = history.inspect(replies, 5)
    assert [r["turn"] for r in rows] == list(range(1, 6))
    assert rows == history.inspect(replies[::-1], 5)
    earlier = [r for r in replies if r.visible_from < trigger]
    assert rows[: trigger - 1] == history.inspect(earlier, trigger - 1)
    for row in rows:
        turn = row["turn"]
        assert row["errors"] == row["pairs"] == int(failure.visible_from <= turn < trigger)
        assert row["added_errors"] == row["added_pairs"] == int(turn >= trigger)
        assert row["lost_errors"] == row["lost_pairs"] == 0
        assert row["restore"] == ([7] if turn == trigger else [])
        assert row["restored"] == ([7] if turn >= trigger else [])
    for secret in (REQ, normal.pod, DONE["session"], ERROR["error"]):
        assert secret not in repr(replies) + json.dumps(rows)


def test_same_counts_but_wrong_request_still_requires_a_repair():
    rows = _filler()
    rows[29:32] = _complete(REQ), _error("real"), _complete("real", 500, 5)
    page = _reply(1, 2, *rows)
    page = replace(page, preview=log_preview.select(page.body, 2, "ends"))
    row = history.inspect([page, _reply(2, 2, ERROR, DONE)], 2)[-1]
    assert row["errors"] == row["pairs"] == 1
    assert row["added_errors"] == row["lost_errors"] == 1
    assert row["added_pairs"] == row["lost_pairs"] == 1
    assert row["restore"] == [1]


def test_cross_page_error_cannot_supply_the_missing_detail():
    rows = _filler()
    rows[0], rows[30] = DONE, ERROR
    page = _reply(2, 3, *rows)
    page = replace(page, preview=log_preview.select(page.body, 2, "ends"))
    row = history.inspect([_reply(1, 2, ERROR), page], 3)[-1]
    assert row["errors"] == row["pairs"] == row["lost_pairs"] == 1
    assert row["lost_errors"] == 0
    assert row["restore"] == [2]


def test_rereads_count_per_page_but_a_different_target_vetoes_both():
    first = _reply(1, 2, ERROR, DONE, ERROR, DONE)
    second = _reply(2, 3, ERROR, DONE)
    other = _reply(3, 4, ERROR, DONE, pod="frontend-another-pod")
    rows = history.inspect([first, second, other], 4)
    assert [row["pairs"] for row in rows] == [0, 1, 2, 0]
    assert all(row["errors"] == row["pairs"] and not row["restored"] for row in rows)


@pytest.mark.parametrize(
    "invalid",
    [
        {"fingerprint": b"x" * 32},
        {"indexes": (False, 1)},
        {"indexes": (0, 1.0)},
        {"indexes": (1, 0)},
        {"indexes": (0, 0)},
        {"indexes": (-1, 0)},
        {"indexes": (0, 2)},
        {"count": 1},
        {"count": 2.0},
    ],
)
def test_bad_page_is_rejected_even_if_its_length_looks_complete(invalid):
    reply = _reply(1, 2, ERROR, DONE)
    with pytest.raises(ValueError):
        history.inspect([replace(reply, preview=replace(reply.preview, **invalid))], 2)


@pytest.mark.parametrize("call,visible", [(True, 2), (1.0, 2), (0, 2), (1, 1), (1, 2.0), (1, 3)])
def test_bad_coordinates(call, visible):
    with pytest.raises(ValueError):
        history.inspect([_reply(call, visible, DONE)], 2)


def test_duplicate_call_cannot_alias_the_restore_target():
    with pytest.raises(ValueError):
        history.inspect([_hidden(1, 2), _reply(1, 3, ERROR, DONE)], 3)


def test_cascading_restore_rechecks_other_requests_exposed_on_the_same_page():
    # Recovering the first error uncovers a second one vetoed by a different shortened page.
    rows = _filler()
    rows[1:5] = ERROR, DONE, _error("other"), _complete("other", 500, 5)
    one = _reply(1, 3, *rows)
    one = replace(one, preview=log_preview.select(one.body, 2, "ends"))
    rows = _filler()
    rows[3] = _complete("other")
    two = _reply(2, 2, *rows)
    extra = _reply(3, 2, *_filler())
    final = history.inspect([two, one, extra], 3)[-1]
    assert final["errors"] == final["pairs"] == final["lost_pairs"] == 1
    assert final["restore"] == [1, 2]


def test_duplicate_key_veto_without_a_valid_hidden_record():
    rows = _filler()
    rows[3] = '{"message":"request error","http.req.id":"other","http.req.id":"private-request"}'
    bad = _reply(2, 3, *rows)
    bad = replace(bad, preview=log_preview.select(bad.body, 2, "ends"))
    final = history.inspect([_reply(1, 2, ERROR, DONE), bad], 3)[-1]
    assert final["pairs"] == 0 and final["added_pairs"] == 1
    assert final["restore"] == [2]


@pytest.mark.parametrize("bad", [None, False, 0, "", [], 2.0])
def test_typed_target(bad):
    with pytest.raises(ValueError):
        history.inspect([replace(_reply(1, 2, DONE), target=bad)], 2)


def test_aggregate_pricing_only_charges_for_decisions_since_repair():
    from scripts import frontend_preview_eval

    stats = frontend_preview_eval._history([_hidden(1, 2), _reply(3, 4, ERROR, DONE)], 6, {1: 31, 3: 0})
    assert stats["turns_with_pages"] == 5 and stats["page_exposures"] == 8
    assert stats["removed_before_repair"] == 155
    assert stats["removed_after_repair"] == 62
    assert stats["restored_cost"] == 93
    assert stats["repair_turns"] == stats["restored_pages"] == stats["changed_runs"] == 1
    assert stats["changed_turns"] == stats["added_pairs"] == stats["added_errors"] == 3


def test_no_frontend_pages_still_counts_all_turns():
    from scripts import frontend_preview_eval

    assert +frontend_preview_eval._history([], 3, {}) == {"turns": 3}
