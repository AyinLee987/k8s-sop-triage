"""A preview or de-identified exercise must never reintroduce a clock-conflicted pair."""

import json

import pytest
from test_cart_rpc_rejection import _raw as archived
from test_cart_source_conflict import pair, start
from test_frontend_history import _reply
from test_frontend_preview import _filler
from test_visible_failures import STAMP, logs

from experiments.log_sample import history_citations
from triage import frontend_history


@pytest.mark.parametrize("failure_turn,start_turn", [(2, 2), (2, 3), (3, 2)])
@pytest.mark.parametrize("stamp,veto", [("041000001", True), ("041", False), ("040999999", False)])
def test_restore_hidden_start_only_when_it_changes_the_visible_evidence(failure_turn, start_turn, stamp, veto):
    err, done = pair("private-request")
    rows = _filler()
    rows[30] = start(done, timestamp=STAMP + stamp + "Z")
    failure = _reply(7, failure_turn, err, done)
    clock = _reply(2, start_turn, *rows)
    assert 30 not in clock.preview.indexes
    change = max(start_turn, failure_turn)
    view = frontend_history.inspect([failure, clock], 4)
    assert view == frontend_history.inspect([clock, failure], 4)
    for row in view:
        turn = row["turn"]
        assert row["errors"] == int(turn >= failure_turn)
        assert row["pairs"] == int(turn >= failure_turn and not (turn >= change and veto))
        assert row["added_pairs"] == int(turn >= change and veto)
        assert not (row["lost_errors"] or row["added_errors"] or row["lost_pairs"])
        assert row["restore"] == ([2] if veto and turn == change else [])
        assert row["restored"] == ([2] if veto and turn >= change else [])
    assert "private" not in json.dumps(view)


@pytest.mark.parametrize("start_page", ["same", "earlier", "later"])
@pytest.mark.parametrize("stamp,veto", [("041000001", True), ("041", False)])
def test_project_keeps_http_failure_and_only_paired_error_rows(start_page, stamp, veto):
    err, done = pair("private-request")
    begin = start(done, timestamp=STAMP + stamp + "Z")
    body = logs(err, done)
    source = logs(begin)
    pages = {"same": [logs(err, done, begin)], "earlier": [source, body], "later": [body, source]}[start_page]
    raw = archived(*pages)
    (page,) = history_citations.project(raw, (2 if start_page == "earlier" else 1,))
    rows = page["rows"]
    assert [(r[0], r[4], r[5]) for r in rows] == ([] if veto else [(1, "E", None)]) + [(2, "C", 500)]
    assert "private" not in json.dumps(page)
