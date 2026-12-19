"""Private repair candidates need both original requests and both verified replies."""

import json
from copy import deepcopy

import pytest
from test_drift_first_verified import _example
from test_query_comparison import entry
from test_tool_localization_query import _raw

from scripts import slice_pair_controls as lab
from triage import drift_first_notice, slice_pair


def _example_history():
    return _example()["messages"][:-1]


def _revise(history, index, *, request=None, result=None):
    req = history[1]["tool_calls"][index]
    msg = next(m for m in history if m.get("tool_call_id") == req["id"])
    fn = req["function"]
    args = json.loads(fn["arguments"])
    prefix, meta, wire = msg["content"].split("\n")
    data = json.loads(wire)
    if request:
        old = fn["arguments"]
        args.update(request)
        fn["arguments"] = json.dumps(args, separators=(",", ":"))
        assert old in prefix
        prefix = prefix.replace(old, fn["arguments"])
    if result:
        result(data)
    msg["content"] = "\n".join([prefix, meta, json.dumps(data)])


def _check(h, *, compacted=False):
    before = deepcopy(h)
    offer = slice_pair.preview(h, compacted=compacted)
    assert h == before
    public = repr(offer) + json.dumps(offer.summary())
    assert all(
        x not in public
        for x in ("request-a", "edge-a", "namespace", "boutique", "Cannot index", "jq_expr", "private")
    )
    return offer


@pytest.mark.parametrize("reverse_calls", [True, False])
@pytest.mark.parametrize("reverse_replies", [True, False])
def test_issue_order_is_distinct_from_arrival_order_and_original_notice(reverse_calls, reverse_replies):
    h = _example_history()
    if reverse_calls:
        h[1]["tool_calls"].reverse()
    if reverse_replies:
        h[2:] = h[2:][::-1]
    first = drift_first_notice.review(h[:2], compacted=False)
    assert first["items"] == [{"issued": 1 if reverse_calls else 2, "kind": "metadata_path"}]
    assert _check(h[:2]).params is None and _check(h[:-1]).params is None
    offer = _check(h)
    assert offer.params == {**lab._SCOPE, "jq_expr": lab._PROGRAMS["joint"]}
    assert offer.summary() == {
        "state": "confirm_pair",
        "turn": 1,
        "address_issued": 2 if reverse_calls else 1,
        "label_issued": 1 if reverse_calls else 2,
        "tool": "kubernetes_jq_query",
        "fields": ["slice_name", "service_label", "all_addresses"],
    }
    assert drift_first_notice.review(h, compacted=False) == {**first, "state": "prior"}
    offer.params["kind"] = "private"
    assert _check(h).params["kind"] == "endpointslices"


def test_do_not_turn_an_existing_scope_or_row_filter_into_an_unfiltered_query():
    h = _example_history()
    _revise(h, 1, request={"filter_pattern": "edge"})
    assert _check(h).state == "review_row_filter"
    for field, value in (
        ("namespace", "other"),
        ("field_selector", "metadata.name=edge-a"),
        ("label_selector", "app=shop"),
    ):
        h = _example_history()
        _revise(h, 1, request={field: value}, result=lambda d, scope={field: value}: d["scope"].update(scope))
        assert _check(h).state == "review_scope"


@pytest.mark.parametrize("change", ["extra_key", "filter", "omit_name", "wrap", "rename", "filtered_address"])
def test_no_silent_rewrite_of_another_address_query(change):
    h = _example_history()
    expr = json.loads(h[1]["tool_calls"][0]["function"]["arguments"])["jq_expr"]
    alt = {
        "extra_key": expr[:-1] + ", ports:.ports}",
        "filter": expr.replace(".items[] |", '.items[] | select(.metadata.name=="edge-a") |'),
        "omit_name": expr.replace("name: .metadata.name, ", ""),
        "wrap": "[" + expr + "]",
        "rename": expr.replace("addresses:", "ready:"),
        "filtered_address": expr.replace(".ip]", ".ip | select(. != null)]"),
    }[change]
    _revise(h, 0, request={"jq_expr": alt})
    assert _check(h).params is None


@pytest.mark.parametrize(
    "change",
    [
        "extra_column",
        "wrong_label",
        "valid_label",
        "bad_api",
        "extra_result",
        "wrong_id",
        "duplicate_id",
        "conflict",
        "wrong_count",
        "stale_echo",
        "duplicate_name",
        "not_missing",
    ],
)
def test_bad_or_distinct_evidence_does_not_offer_a_query(change):
    h = _example_history()
    columns = json.loads(h[1]["tool_calls"][1]["function"]["arguments"])["columns"]
    if change == "extra_column":
        _revise(
            h,
            1,
            request={"columns": columns + ",PORT:.ports[0].port"},
            result=lambda d: d.update(header="NAME SVC PORT", rows=["edge-a <none> 80", "edge-b <none> 81"]),
        )
    elif change == "wrong_label":
        _revise(h, 1, request={"columns": columns.replace("service-name", "team")})
    elif change == "valid_label":
        _revise(h, 1, request={"columns": columns.replace("kubernetes.io", r"kubernetes\.io")})
    elif change == "bad_api":
        _revise(h, 0, result=lambda d: d["scope"].update(api_version="other/v1"))
    elif change == "extra_result":
        _revise(h, 0, result=lambda d: d.update(results=[{}], matches_found=1, total_items_processed=1))
    elif change == "wrong_id":
        h[3]["tool_call_id"] = "private"
    elif change == "duplicate_id":
        h[3]["tool_call_id"] = h[2]["tool_call_id"]
    elif change == "conflict":
        h[2]["error"] = "private"
    elif change == "stale_echo":
        h[2]["content"] = h[2]["content"].replace("service-name", "other")
    elif change == "duplicate_name":
        _revise(h, 1, result=lambda d: d.update(rows=[d["rows"][0]] * 2))
    elif change == "not_missing":
        _revise(h, 1, result=lambda d: d.update(rows=["edge-a ship", "edge-b cart"]))
    else:
        _revise(h, 1, result=lambda d: d.update(count=3))
    assert _check(h).params is None


def test_never_extend_a_batch_past_answer_or_compaction_or_missing_confirmation():
    assert _check(_example()["messages"]).params is None
    for compacted in (True, 0, None):
        assert _check(_example_history(), compacted=compacted).params is None
    h = _example_history()
    h[1]["tool_calls"].pop()
    h.pop(2)
    assert _check(h).state == "review_batch"


def test_existing_identical_lookup_is_held_even_at_a_later_turn():
    h = _example_history()
    first = _raw([entry(expr=lab._PROGRAMS["joint"], change={"kind": "endpointslices"})])["messages"]
    assert json.loads(first[2]["tool_calls"][0]["function"]["arguments"]) == {
        **lab._SCOPE,
        "jq_expr": lab._PROGRAMS["joint"],
    }
    prior = [*first[:-1], *h[1:]]
    assert _check(prior).state == "review_previous"
    assert _check(prior).params is None


def test_public_example_and_independent_fixed_control_must_match_exactly(monkeypatch):
    assert lab.example()["after_both"]["address_issued"] == 1
    monkeypatch.setitem(lab._PROGRAMS, "joint", lab._PROGRAMS["first"])
    with pytest.raises(ValueError):
        lab.example()
