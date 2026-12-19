"""First subsequent requests are independent of receipt quality and arrival order."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_rows import _ROW, _origin, _page
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_metadata_first as first
from triage import decision_drift


def _trace(h):
    before = deepcopy(h)
    result = first.trace(h, decision_drift.first_verified(decision_drift.locate(h, compacted=False)))
    assert before == h
    assert not any(
        s in json.dumps(result)
        for s in ("private", "metadata.", "7654321", "2026-", "jq_expr", "tool_call_id")
    )
    return result


def _audit(raw):
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    [row] = first.audit(raw["messages"], raw["tool_calls"])
    assert before == raw
    assert "private" not in json.dumps(row)
    return row


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_and_unrelated_requests_cannot_displace_later_tied_table_and_jq(reverse):
    other = _origin(namespace="another")
    good = _page([_ROW])
    raw = _raw([good], [_origin(), deepcopy(good)], [other], [_origin(), deepcopy(good)], [deepcopy(good)])
    if reverse:
        h = raw["messages"]
        h[-5:-3] = reversed(h[-5:-3])
    row = _audit(raw)
    assert row["issued"] == 2 and row["first_values"] == [6]
    assert [(x["issued"], x["tool"]) for x in row["peers"]] == [(5, "table"), (6, "jq")]
    result = first.counts([row])
    assert result["tied"] == result["first_value"] == 1 and result["requests"] == 2


def test_no_visible_result_at_issue_time_and_no_replacement_by_a_later_success():
    empty = _page([dict(_ROW, r=None)])
    raw = _raw([_origin()], [empty], [_page([_ROW])])
    h = raw["messages"]
    assert _trace(cli._through(h, 1)) == []
    [draft] = _trace(cli._through(h, 2))
    [sent] = draft["peers"]
    assert sent["issued"] == 2 and "state" not in sent and "visible_from" not in sent
    [received] = _trace(cli._through(h, 3))
    assert sent["projection"] == {"target": "key", "selected": False} and "values" not in sent
    assert received["peers"] == [
        {
            **sent,
            "state": "nonempty",
            "visible_from": 3,
            "values": {"mode": "key", "named": True, "selected": False, "rows": 1, "nonblank": 0},
        }
    ]
    assert _trace(h) == [received]
    row = _audit(raw)
    assert row["first_values"] == [3]
    assert first.counts([row])["first_value"] == 0


def test_changed_selectors_and_original_text_filter_are_separate_from_later_values():
    raw = _raw([_origin(pattern="private")], [_origin(label="app=private")], [_page([_ROW])])
    row = _audit(raw)
    [peer] = row["peers"]
    assert row["table_filter"] and not peer["table_filter"]
    assert peer["changed_selectors"] == ["label_selector"] and row["first_values"] == [3]


def test_malformed_first_reply_is_not_skipped_but_a_forged_origin_invalidates_the_link():
    h = _raw([_origin()], [_page([_ROW])], [_page([_ROW])])["messages"]
    h[5]["content"] = h[5]["content"].replace("replicasets", "pods", 1)
    [entry] = _trace(h)
    [peer] = entry["peers"]
    assert peer["issued"] == 2 and peer["state"] == "unverified"
    h[3]["content"] = h[3]["content"].replace("replicasets", "pods", 1)
    assert not _trace(h)


def test_no_eligible_peer_and_no_unverified_archive_join():
    row = _audit(_raw([_origin()], [_origin(namespace="another")]))
    assert row["peers"] == row["first_values"] == []
    raw = _raw([_origin()], [_page([_ROW])])
    raw["tool_calls"][-1]["result"]["data"] = "{}"
    with pytest.raises(ValueError):
        first.audit(raw["messages"], raw["tool_calls"])
