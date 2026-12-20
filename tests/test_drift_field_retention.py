"""Retention evidence is per original request, not the number of tool replies."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_rows import _OLD, _ROW, _origin, _page
from test_tool_localization_query import _raw

from scripts import drift_field_retention as check


def _audit(*batches):
    raw = _raw(*batches)
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    counts = check.audit(raw["messages"], raw["tool_calls"])
    assert raw == before
    assert not any(x in json.dumps(counts) for x in ("private", "7654321", "deployment.", "2026-"))
    return counts


def _row(t, named, *, blank=False, selected=False, filtered=False):
    return {
        "turn": t,
        "projection": {"nonblank": int(not blank), "named": named, "selected": selected},
        "table_filter": filtered,
    }


def test_preserve_all_tied_first_pages_and_no_later_backfill():
    pages = [
        _row(2, True, blank=True),
        _row(3, False),
        _row(3, True, selected=True),
        _row(4, True, filtered=True),
    ]
    for seq in (pages, pages[::-1]):
        totals = check.classify("ALIAS:.metadata.name", check._first_values(seq))
        assert totals["mixed_name_pages"] == totals["kept_name"] == totals["jq_filter"] == 1
        assert totals["page_links"] == 2
        assert not totals["table_filter"]
    only = [pages[0], pages[1], pages[3]]
    totals = check.classify("ALIAS:.metadata.name", check._first_values(only))
    assert totals["no_direct_name"] == 1 and not totals["kept_name"]


def test_name_looking_alias_does_not_prove_an_original_name_request():
    totals = check.classify("NAME:.metadata.uid", [_row(3, False)])
    assert totals["neither_named"] == 1 and not totals["source_name"]
    assert check.classify("NAME:.metadata.uid", [_row(3, True)])["added_name"] == 1


def test_multiple_diagnostics_cannot_hide_a_tied_metadata_request(monkeypatch):
    meta = {"kind": "metadata_path", "issued": 3, "turn": 2}
    monkeypatch.setattr(
        check.decision_drift, "first_verified", lambda r: [{**meta, "kind": "invalid_field_selector"}]
    )
    assert check._origins({"metadata_checks": [{**meta, "turn": 4}, meta, {**meta, "issued": 4}]}) == [meta]


def test_same_receipt_used_by_two_sources_counts_once_as_a_page():
    totals = _audit([_origin(), _origin(names=())], [_page([_ROW])])
    assert totals["origins"] == totals["page_links"] == totals["kept_name"] == 2
    assert totals["independent_pages"] == totals["matched_some_revision"] == 1


def test_names_alone_are_not_evidence_of_a_matching_creation_time():
    totals = _audit([_origin()], [_page([dict(_ROW, created=_OLD)])])
    assert totals["kept_name"] == totals["row_comparison"] == 1
    assert not totals["matched_some_revision"]


@pytest.mark.parametrize("other", ["earlier", "parallel", "blank", "different"])
def test_no_later_same_scope_verified_value(other):
    page = _page([_ROW])
    if other == "earlier":
        totals = _audit([page], [_origin()])
    elif other == "parallel":
        totals = _audit([_origin(), page])
    elif other == "blank":
        totals = _audit([_origin()], [_page([dict(_ROW, r=None)])])
    else:
        totals = _audit([_origin(namespace="elsewhere")], [page])
    assert totals["no_comparable_value"] == 1 and not totals["has_value"]


def test_mismatched_archive_is_rejected():
    raw = _raw([_origin()], [_page([_ROW])])
    raw["tool_calls"][1]["result"]["data"] = "{}"
    with pytest.raises(ValueError):
        check.audit(raw["messages"], raw["tool_calls"])
