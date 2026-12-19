"""Check issue and visibility coordinates independently from the dispatch order in storage."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_endpoint_retry import BOTH, ITERATE
from test_tool_localization_query import _raw

from scripts import drift_address_audit as audit


def _review(*batches):
    raw = _raw(*batches)
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    result = audit.audit(raw["messages"], raw["tool_calls"])
    assert before == raw
    assert not any(
        token in json.dumps(result) for token in ("boutique", "Cannot index", "private-", ".items", "jq_expr")
    )
    return result


def test_parallel_empty_and_error_keep_distinct_coordinates():
    counts, (first, second) = _review(
        [query(IP.replace("|", '|select(.metadata.name=="edge-a")|')), query(BOTH, err=BAD_IP)]
    )
    assert counts["drafts"] == 2 and counts["exact"] == counts["untested_address"] == 1
    assert counts["visible_additional_runs"] == counts["confirmed_runs"] == 1
    assert first["state"] == "untested_address" and "already_counted" not in first
    assert first["archive"] == 2 and first["issued"] == 1 and first["visible_from"] == 2
    assert second == {
        "turn": 1,
        "issued": 2,
        "archive": 1,
        "visible_from": 2,
        "baseline_turn": None,
        "access": "nested",
        "nested_ports": True,
        "state": "exact",
        "already_counted": False,
    }


def test_repeated_access_is_counted_once_and_confirmation_cannot_precede_its_draft():
    counts, rows = _review([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])
    assert [row["already_counted"] for row in rows] == [False, True]
    assert counts["draft_earlier_runs"] == counts["visible_tied_runs"] == 1
    assert counts["additional_calls"] == counts["overlap"] == 1


@pytest.mark.parametrize(
    "item",
    [
        query(ADDRESS, OK),
        query(IP, err=BAD_IP, kind="endpoints", version="v1"),
        query(IP.replace(".ip", ".not_ip"), err=BAD_IP),
    ],
)
def test_unsupported_or_correct_expression_stays_out(item):
    counts, rows = _review([item])
    assert not rows and not counts["drafts"]


@pytest.mark.parametrize(
    "item",
    [
        query(IP, err=BAD_IP, version="private-test/v1"),
        query(IP, err=ITERATE),
        query(IP, err=BAD_IP.replace('"ip"', '"id"')),
        query(IP, notes=["warning"]),
    ],
)
def test_no_confirmation_without_the_correct_group_and_diagnostic(item):
    counts, (row,) = _review([item])
    assert not counts["exact"] and row["state"] not in {"exact", "untested_address"}
    assert "already_counted" not in row


def test_invalid_archive_disallows_a_finding():
    raw = _raw([query(IP, err=BAD_IP)])
    raw["tool_calls"][0]["result"]["data"] = "{}"
    with pytest.raises(ValueError):
        audit.audit(raw["messages"], raw["tool_calls"])
