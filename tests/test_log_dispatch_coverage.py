"""Separate a decoding failure from a safe repair and from an unrelated advisory."""

import json
from copy import deepcopy

import log_dispatch_coverage as report
import pytest
from test_log_arguments import ERR, FIXED, broken
from test_table_dispatch import _prefix
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import dispatch_comparison
from triage import dispatch_draft, dispatch_review, log_envelope, tool_evidence


def _request(args):
    prefix = _prefix([result(params=FIXED)])
    prefix[-1]["tool_calls"][0]["function"]["arguments"] = args
    return prefix


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "{}",
        "[]",
        "null",
        "42",
        '"abc"',
        '{"a":1,"a":2}',
        '{"x":NaN}',
        "[" * 3500,
        '{"limit":' + "9" * 5500 + "}",
    ],
)
def test_only_actual_json_decoder_errors_use_the_parse_fallback(text):
    prefix = _request(text)
    review = dispatch_review.plan(prefix, static_checks=True)
    assert review.state == "ready"
    assert [n.summary["reason"] for n in review.items] == (
        ["invalid_json"] if text in ("", "{") else []
    )


def test_do_not_replace_more_specific_quote_advice():
    prefix = _request(broken())
    (old,) = dispatch_review.plan(prefix).items
    (new,) = dispatch_review.plan(prefix, static_checks=True).items
    assert old == new and new.summary["reason"] == "unquoted" and new.params is not None


def _bad():
    raw = _raw([result(params={}, status="error", body=ERR + ":\n\n")])
    client = raw["tool_calls"][0]
    client["result"].update(params={}, error=ERR, data=None)
    req = raw["messages"][2]["tool_calls"][0]
    req["function"]["arguments"] = '{"filter": ' + SECRET + ', "namespace":"boutique"}'
    header = {k: client[k] for k in ("tool_name", "tool_call_id")}
    raw["messages"][3]["content"] = (
        tool_evidence._META + json.dumps(header) + ERR + ":\n\n"
    )
    return raw


def test_malformed_json_outside_the_supported_repair_domain_is_held_for_review():
    raw = _bad()
    prefix = raw["messages"][:3]
    before = deepcopy(raw)
    assert not dispatch_review.plan(prefix).items
    (notice,) = dispatch_review.plan(prefix, static_checks=True).items
    assert notice.summary["reason"] == "invalid_json" and "field" not in notice.summary
    assert notice.summary["action"] == "verify" and notice.params is None
    assert SECRET not in repr(notice)
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"
    (row,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
    assert (
        row["status"] == "error" and row["before"] == "arguments" and not row["preview"]
    )
    assert raw == before


def test_do_not_count_a_mismatched_failure_receipt():
    raw = _bad()
    raw["tool_calls"][0]["result"]["error"] = "an unrelated failure"
    with pytest.raises(ValueError):
        dispatch_comparison.audit(raw, static_checks=True)
    (row,) = report._trace(raw["messages"], raw["tool_calls"])
    assert row["issue"] == "unknown" and row["evidence"] == "unverified"
    assert row["static"] == "other"


def test_a_different_warning_on_the_same_request_is_not_a_match():
    raw = _bad()
    (row,) = report._trace(raw["messages"], raw["tool_calls"])
    assert row["default"] == "none" and row["static"] == "match"
    assert not report._matches(
        "pod_not_found", {}, {"category": "log_filter", "reason": "filter_conflict"}
    )
    row.update(source="test", trace=1)
    summary = report._summary(
        [row, {**row, "default": "other", "static": "other", "issue": "pod_not_found"}]
    )
    assert summary["failures"] == 2 and summary["traces_with_failures"] == 1
    assert (
        summary["default"]["any_on_failure"] == 1
        and summary["default"]["matching"] == 0
    )
    assert (
        summary["static"]["matching"] == 1 and summary["static"]["any_on_failure"] == 2
    )


def test_no_json_parse_failure_is_inferred_from_a_nonstring_argument():
    assert not log_envelope.invalid_json(FIXED)


_REFUSAL = (
    "The tool call result is too large to return: 25001/25000 tokens.\n\n"
    "Try to repeat the query but proactively narrow down the result so that the tool answer "
    "fits within the allowed number of tokens."
)


@pytest.mark.parametrize("tail", ["", " detail"])
def test_size_diagnostic_requires_exact_receipt_and_cannot_count_as_prediction(tail):
    text = _REFUSAL + tail
    raw = _raw(
        [
            result(params=FIXED, status="error", body=text + ":\n\n"),
            result(params={**FIXED, "limit": 75}, body=_REFUSAL),
        ]
    )
    raw["tool_calls"][0]["result"].update(error=text, data="", return_code=0)
    first, sibling = report._trace(raw["messages"], raw["tool_calls"])
    assert first["returned"] == 2 and first["issued"] == 1
    assert first["issue"] == ("other_error" if tail else "oversized")
    assert first["default"] == first["static"] == "none"
    assert first.get("after_reply") == (
        None if tail else {"visible_from": 2, "cap": 25000}
    )
    assert "after_reply" not in sibling and sibling["issue"] == "success"
