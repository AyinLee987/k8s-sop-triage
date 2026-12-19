"""No archived object names, IDs, values or free text go into the combined report."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_followup import _DIRECT as LABEL
from test_drift_metadata_followup import _ENTRY, _first
from test_drift_metadata_rows import _OLD, _ONE, _ROW, _START, _origin, _page, _pick
from test_endpoint_query import query
from test_tool_localization_query import _raw

from scripts import drift_followup as replay
from scripts import drift_metadata_links as links


def _review(*batches):
    raw = _raw(*batches)
    raw["tool_calls"].reverse()
    h, archive = raw["messages"], raw["tool_calls"]
    before = deepcopy(raw)
    legacy = replay.audit(h, archive)
    report = replay.audit(h, archive, verified=True)
    assert before == raw
    assert all("cross_tool" not in r for r in legacy["rows"])
    [row] = report["rows"]
    assert "single_page" not in row
    tally = links.counts(report["rows"])
    body = "\n".join(links.render({"records": {"demo": report}, "cross_tool": tally}))
    assert not any(
        s in body + json.dumps(report)
        for s in (_ONE, _START, _OLD, "7654321", "private-", "jq_expr", "metadata.")
    )
    return row["cross_tool"], tally, body


def test_different_tool_results_have_their_own_clock():
    old = _page([_ROW])
    later = _page([dict(_ROW, created=_OLD)])
    info, tally, text = _review([old], [_origin(), deepcopy(old)], [later])
    assert [p["archive"] for p in info["pages"]] == [4, 2, 1]
    assert [p["phase"] for p in info["pages"]] == ["earlier", "parallel", "later"]
    assert tally["earlier_match"] == tally["parallel_match"] == tally["named"] == 1
    assert not tally["matched"] and "#4 有 1 个值（具名） | — | #1 有 1 个、#3 有 1 个" in text


def test_named_partial_followup_with_revision_and_missing_neighbor():
    item = _page([_ROW], _pick('.metadata.name=="private-a"'))
    info, tally, text = _review([_origin()], [item])
    assert tally["matched"] == 1 and "显示 2 行" in text and "另筛对象" in text
    assert info["pages"][0]["comparison"] == {
        "with_revision": 1,
        "without_revision": 0,
        "unpaired_original": 1,
    }


def test_empty_table_has_no_objects_to_pair_even_with_named_later_values():
    info, tally, text = _review([_origin(names=(), pattern="private-filter")], [_page([_ROW])])
    assert info["original"] == "empty" and "空表" in text
    assert tally["named"] == 1 and not tally["matched"] and "comparison" not in info["pages"][0]


def test_name_missing_or_selector_changed():
    only = LABEL.replace("name: .metadata.name, ", "")
    _, tally, text = _review([_first(pattern="private-filter")], [query(only, [{"value": "private-web"}])])
    assert tally["values"] == 1 and not tally["named"] and "无对象名" in text
    info, tally, _ = _review([_first(label="tier=backend")], [query(LABEL, [_ENTRY])])
    assert tally["later"] == 1 and not tally["same_selectors"] and "projection" not in info["pages"][0]


def test_same_page_used_for_several_actions_only_within_one_record():
    info, tally, _ = _review([_first()], [query(LABEL, [_ENTRY])])
    info["pages"][0]["issued"] = 4
    key = {"issued": 3, "cross_tool": info}
    a = {"issued": 1, "single_page": {"issued": [4]}}
    b = {"issued": 2, "single_page": {"issued": [4]}}
    records = {"demo": {"rows": [b, a, key]}, "other": {"rows": [key]}, "third": {"rows": [a, b]}}
    lines = links.render({"records": records, "cross_tool": tally})
    assert [line for line in lines if "只算一页" in line] == [
        "demo 的 #4 同时为 #1、#2、#3 提供了证据，只算一页。"
    ]


def test_wrong_archive_is_not_hidden_by_no_same_tool_retry():
    raw = _raw([_origin()], [_page([_ROW])])
    raw["tool_calls"][1]["result"]["data"] += "edited"
    with pytest.raises(ValueError):
        replay.audit(raw["messages"], raw["tool_calls"], verified=True)
