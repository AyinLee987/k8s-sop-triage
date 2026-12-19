"""A visible later jq result can be linked without an archive or future messages."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_followup import _DIRECT as LABEL
from test_drift_metadata_followup import _ENTRY, _first
from test_drift_metadata_rows import _OLD, _ROW, _origin, _page
from test_endpoint_query import query
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_prefix_metadata as meta
from triage import decision_drift


def _trace(h):
    before = deepcopy(h)
    report = decision_drift.locate(h, compacted=False)
    assert report
    result = meta.trace(h, decision_drift.first_verified(report))
    assert before == h
    assert not any(
        s in json.dumps(result) for s in ("private-", "7654321", "2026-", "metadata.", "jq_expr", "archive")
    )
    return result


def test_evidence_only_on_arrival_with_separate_clocks_and_no_future():
    page = _page([_ROW])
    h = _raw([page], [_origin(), deepcopy(page)], [deepcopy(page)])["messages"]
    for t in (1, 2, 3):
        assert not _trace(cli._through(h, t))
    [item] = _trace(h)
    assert item == {
        "prior_turn": 2,
        "prior_issued": 2,
        "prior_visible_from": 3,
        "turn": 3,
        "issued": 4,
        "visible_from": 4,
        "table_filter": False,
        "resource": "replicasets",
        "projection": {"mode": "key", "named": True, "selected": False, "rows": 1, "nonblank": 1},
        "comparison": {"original_rows": 2, "same_name_and_creation": 1, "with_revision": 1},
    }
    h[5:7] = reversed(h[5:7])
    assert _trace(h) == [item]


def test_two_parallel_origins_do_not_merge_rows_or_reuse_source_identity():
    h = _raw([_origin(), _origin(names=())], [_page([_ROW]), _page([dict(_ROW, created=_OLD)])])["messages"]
    rows = _trace(h)
    assert [(r["prior_issued"], r["issued"]) for r in rows] == [(1, 3), (2, 3), (1, 4), (2, 4)]
    assert rows[0]["comparison"]["with_revision"] == 1
    assert rows[2]["comparison"]["same_name_and_creation"] == 0
    assert all("comparison" not in r for r in (rows[1], rows[3]))
    h[3:5] = reversed(h[3:5])
    h[6:8] = reversed(h[6:8])
    assert _trace(h) == rows


@pytest.mark.parametrize(
    "problem",
    [
        "namespace",
        "scope",
        "resource",
        "api",
        "source_echo",
        "page_echo",
        "absent",
        "duplicate",
        "wrong_key",
        "unrelated",
    ],
)
def test_scope_timing_and_echo_must_be_verified_at_both_ends(problem):
    source = _origin()
    page = _page([_ROW])
    if problem == "namespace":
        source = _origin(namespace="elsewhere")
    if problem == "scope":
        source = _origin(label="tier=backend")
    if problem == "resource":
        page = query(LABEL, [_ENTRY])
    if problem == "api":
        page = _page([_ROW], version="apps/v2")
    if problem == "absent":
        page = _page([dict(_ROW, r=None)])
    if problem == "duplicate":
        page = _page([_ROW, _ROW])
    if problem == "wrong_key":
        page["result"]["params"]["jq_expr"] = page["result"]["params"]["jq_expr"].replace(
            "revision", "version"
        )
    h = _raw([source], [page])["messages"]
    if problem in ("source_echo", "page_echo"):
        i = 3 if problem == "source_echo" else 5
        h[i]["content"] = h[i]["content"].replace("replicasets", "other", 1)
    if problem == "unrelated":
        h = _raw([_origin()], [_first()], [query(LABEL, [_ENTRY])])["messages"]
    assert not _trace(h)


def test_later_value_without_object_name_does_not_imply_recovery_or_identity():
    only = LABEL.replace("name: .metadata.name, ", "")
    h = _raw([_first(pattern="private-filter")], [query(only, [{"value": "private-web"}])])["messages"]
    [item] = _trace(h)
    assert item["resource"] == "endpointslices" and item["table_filter"]
    assert item["projection"]["nonblank"] == 1 and not item["projection"]["named"]
    assert "comparison" not in item
