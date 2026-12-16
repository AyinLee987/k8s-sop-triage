"""Only synthetic, pending Holmes requests. No archives or tool dispatch."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED, broken
from test_log_filter_dispatch import _batch, _request
from test_log_filter_guard import CONFLICT
from test_query_arguments import _FILTER, _LABEL, _params
from test_query_arguments import broken as bare_query

from triage import dispatch_review

_LOG = "fetch_pod_logs"
_TABLE = "kubernetes_tabular_query"
_JQ = "kubernetes_jq_query"
_CASES = [
    (_LOG, broken(), FIXED, "filter"),
    (_TABLE, bare_query(), {**_params("table"), "filter_pattern": _FILTER}, "filter_pattern"),
    (_JQ, bare_query("jq"), {**_params("jq"), "label_selector": _LABEL}, "label_selector"),
]
_WITH_EXCLUSION = {**FIXED, "exclude_filter": "private-slow"}


def _items(*prefix):
    before = deepcopy(prefix)
    review = dispatch_review.plan(list(prefix))
    assert prefix == before and review.state == "ready"
    public = json.dumps(review.summary(), ensure_ascii=False, allow_nan=False) + repr(review)
    for token in ("private-", "boutique", FIXED["pod_name"], "2025-", _LABEL, _FILTER, "metadata.name"):
        assert token not in public
    return review.items


def _reply(req):
    return {
        "role": "tool",
        "name": req["function"]["name"],
        "tool_call_id": req["id"],
        "content": "private-unverified-reply",
    }


def _verify(item, reason):
    row = item.summary
    assert row["category"] == "arguments" and row["reason"] == reason
    assert row["action"] == "verify" and item.params is None


@pytest.mark.parametrize(
    "name,raw,expected,field",
    [
        *_CASES,
        *[
            (_LOG, broken(_WITH_EXCLUSION, field), _WITH_EXCLUSION, field)
            for field in ("start_time", "end_time", "exclude_filter")
        ],
        (
            _TABLE,
            bare_query("table", "label_selector"),
            {**_params("table"), "label_selector": _LABEL},
            "label_selector",
        ),
    ],
)
def test_pending_single_scalar_repair_preserves_every_other_field(name, raw, expected, field):
    peer = _request(1, "{}", name="private-irrelevant-tool")
    (item,) = _items(_batch(peer, _request(2, " \n" + raw + "\t", name=name)))
    row = item.summary
    assert row["category"] == "arguments" and row["reason"] == "unquoted"
    assert row["field"] == field and row["action"] == "preview"
    assert row["position"] == row["issued"] == 2 and row["prior"] == []
    assert item.params == expected
    assert not _items(_batch(_request(1, json.dumps(expected), name=name)))


@pytest.mark.parametrize("space", ["", " \n\t "])
def test_missing_log_filter_never_becomes_a_null_draft(space):
    (item,) = _items(_batch(_request(1, broken(replacement=space))))
    _verify(item, "missing_value")
    assert item.summary["field"] == "filter"


def test_quote_that_still_excludes_every_match_emits_only_the_filter_warning():
    (item,) = _items(_batch(_request(1, broken(CONFLICT, "exclude_filter"))))
    assert item.summary["category"] == "log_filter" and item.summary["reason"] == "quote_conflict"
    assert item.summary["action"] == "verify" and item.params is None


@pytest.mark.parametrize("name,raw,expected,field", _CASES)
@pytest.mark.parametrize("omit_null", [False, True])
@pytest.mark.parametrize("order", ["prior", "first", "last", "both"])
def test_duplicate_detection_covers_the_whole_batch_and_prefers_an_earlier_request(
    name, raw, expected, field, omit_null, order
):
    matching = {k: v for k, v in expected.items() if not omit_null or v is not None}
    good = json.dumps(matching, sort_keys=True, indent=2)
    previous = _request(1, good, name=name)
    damaged = _request(2, raw, name=name)
    sibling = _request(3, good, name=name)
    prefix = [_batch(previous), _reply(previous)] if order in ("prior", "both") else []
    batch = [damaged] if order == "prior" else [sibling, damaged] if order == "first" else [damaged, sibling]
    (notice,) = _items(*prefix, _batch(*batch))
    _verify(notice, "already_issued" if prefix else "batch_collision")
    assert notice.summary["position"] == (2 if order == "first" else 1)
    assert notice.summary["field"] == field
    if prefix:
        assert notice.summary["prior"] == [1]


@pytest.mark.parametrize("name,raw,_expected,field", _CASES)
def test_colliding_repairs_with_different_spacing_suppress_both_previews(name, raw, _expected, field):
    calls = [_request(1, raw, name=name), _request(2, "\n" + raw + "\t", name=name)]
    notices = _items(_batch(*calls))
    assert [n.summary["position"] for n in notices] == [1, 2]
    for notice in notices:
        _verify(notice, "batch_collision")
        assert notice.summary["field"] == field


@pytest.mark.parametrize("name,raw,expected,field", _CASES)
def test_a_different_value_or_tool_is_not_a_duplicate(name, raw, expected, field):
    wrong_tool = _request(1, json.dumps(expected), name="private-irrelevant-tool")
    other_value = _request(2, json.dumps({**expected, field: "private-other"}), name=name)
    (item,) = _items(_batch(wrong_tool, _request(3, raw, name=name), other_value))
    assert item.summary["action"] == "preview" and item.params == expected


@pytest.mark.parametrize(
    "name,raw",
    [
        (_LOG, broken(replacement="null")),
        (_LOG, broken(replacement="None")),
        (_LOG, broken({**FIXED, "private-extra": 1})),
        (_LOG, broken().replace('"filter"', '"private-filter"')),
        (_TABLE, bare_query(value="")),
        (_TABLE, bare_query(value="NULL")),
        (_TABLE, bare_query().replace('"filter_pattern"', '"unknown"')),
        (_JQ, bare_query("jq", value="app=")),
        (_JQ, bare_query("jq", value="null")),
        ("private-irrelevant-tool", broken()),
    ],
)
def test_unsupported_or_ambiguous_fields_are_left_alone(name, raw):
    assert not _items(_batch(_request(1, raw, name=name)))


def test_collisions_are_scoped_to_the_repaired_object_even_when_different_fields_are_broken():
    first, other, last = _items(
        _batch(
            _request(1, broken(_WITH_EXCLUSION, "filter")),
            _request(2, broken()),
            _request(3, broken(_WITH_EXCLUSION, "end_time")),
        )
    )
    _verify(first, "batch_collision")
    _verify(last, "batch_collision")
    assert first.summary["field"] == "filter" and last.summary["field"] == "end_time"
    assert other.summary["position"] == 2 and other.summary["action"] == "preview"
    assert other.params == FIXED


def test_matching_history_is_in_issue_order_even_if_multiple_replies_arrive_backwards():
    a = _request(1, json.dumps(FIXED))
    b = _request(2, "{}", name="private-other")
    c = _request(3, json.dumps(FIXED, sort_keys=True))
    (item,) = _items(_batch(a, b, c), _reply(c), _reply(b), _reply(a), _batch(_request(4, broken())))
    _verify(item, "already_issued")
    assert item.summary["prior"] == [1, 3]
    assert item.summary["issued"] == 4 and item.summary["position"] == 1
