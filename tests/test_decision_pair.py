"""Paired tool diagnostics require one request and the corresponding kind of failure."""

from copy import deepcopy

import pytest
from test_dispatch_comparison import _mixed
from test_dispatch_outcomes import _diagnostic, _selector
from test_endpoint_query import BAD_IP, IP, query
from test_endpoint_retry import BOTH
from test_jq_fallback import _EXPR, _error
from test_query_comparison import DENIED, ITERATE
from test_table_columns import _service
from test_tool_coach_arguments import _prefix as args_prefix
from test_tool_coach_log import _pair
from test_tool_coach_query import _prefix

from scripts import decision_pair_audit, dispatch_comparison
from triage import decision_pair


def check(data):
    original = deepcopy(data)
    out = decision_pair.inspect(data)
    assert original == data
    assert all(
        marker not in repr(out)
        for marker in ("private", "SYNTH", "addresses", "tool_call", "filter", "namespace", "boutique")
    )
    return out


@pytest.mark.parametrize("reverse", [False, True])
def test_parallel_observations_keep_issue_order_and_strip_sensitive_fields(reverse):
    data = _prefix([_service(), query(IP, err=BAD_IP)])
    if reverse:
        data[-2:] = data[-2:][::-1]
    assert check(data) == {
        "version": 1,
        "state": "reviewed",
        "through_turn": 1,
        "matches": [
            {"issued": 1, "position": 1, "tool": "table", "diagnostic": "columns", "support": "specific"},
            {"issued": 2, "position": 2, "tool": "jq", "diagnostic": "jq_index", "support": "specific"},
        ],
    }
    assert check(data[:-1])["state"] == "invalid"


@pytest.mark.parametrize("error", [DENIED, ITERATE, None])
def test_no_matching_diagnostic_when_only_the_other_sibling_fails_as_expected(error):
    item = query(IP, err=error) if error else query(IP)
    data = _prefix([item, _service()])
    matches = check(data)["matches"]
    assert len(matches) == 1 and matches[0]["issued"] == 2


def test_only_latest_batch_and_ordinal_not_position():
    data = _prefix([_service(), query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])
    note = check(data)
    assert note["through_turn"] == 2
    assert [(m["issued"], m["position"]) for m in note["matches"]] == [(3, 1)]
    assert not check(_prefix([_service()], [query(IP)]))["matches"]


def test_generic_parser_errors_do_not_prove_a_precise_parameter():
    a, b = _pair()
    assert check([a, b])["state"] == "invalid"
    b["name"] = "fetch_pod_logs"
    logs = check([a, b])["matches"]
    params = check(args_prefix(["table", "jq"]))["matches"]
    assert [m["tool"] for m in logs + params] == ["logs", "table", "jq"]
    assert all(m["support"] == "compatible" for m in logs + params)
    b["content"] += "unexpected suffix"
    assert not check([a, b])["matches"]


@pytest.mark.parametrize("damage", ["identity", "repeat", "name", "late", "resume", "altered", "terminal"])
def test_ineligible_or_ambiguous_history_has_no_coordinates(damage):
    data = _prefix([_service()], [query(IP, err=BAD_IP)])
    if damage == "identity":
        data[-1]["tool_call_id"] = "other"
    elif damage == "repeat":
        data.append(deepcopy(data[-1]))
    elif damage == "late":
        data[-3], data[-2] = data[-2], data[-3]
    elif damage == "resume":
        data[-2]["pending_approval"] = False
    elif damage == "altered":
        data[-1]["result"] = {"result": "extra"}
    elif damage == "terminal":
        data.append({"role": "assistant", "content": "stop"})
    else:
        data[-1]["name"] = "other"
    assert check(data) == {"version": 1, "state": "invalid"}


@pytest.mark.parametrize(
    "field,value",
    [
        ("turn", 7),
        ("issued", 0),
        ("position", 5),
        ("after", "other"),
        ("visible_from", 1),
        ("static_outcome", "category_only"),
    ],
)
def test_independent_receipt_check_rejects_crossed_or_mistimed_controls(field, value):
    data = _mixed()
    ledger = dispatch_comparison.audit(data, static_checks=True)
    pairs, batches = decision_pair_audit._timeline(data["messages"])
    assert batches == 2 and set(pairs) == {1, 3, 5}
    counts = decision_pair_audit._check(pairs, ledger["rows"])
    assert counts["specific"] == 3
    ledger["rows"][0][field] = value
    with pytest.raises(ValueError):
        decision_pair_audit._check(pairs, ledger["rows"])


@pytest.mark.parametrize(
    "item, expected",
    [
        (_selector(error=_diagnostic()), "selector"),
        (_selector(error=_diagnostic(), header="N"), None),
        (_selector(error=_diagnostic("/v1, Resource=services")), None),
        (_selector(error=_diagnostic(label="null")), None),
        (_selector(), None),
        (query(_EXPR, err=_error(_EXPR)), "jq_syntax"),
        (query(_EXPR, err=_error(_EXPR.replace("owner", "wrong"))), None),
        (query(_EXPR, err=_error(_EXPR) + "\nextra"), None),
    ],
)
def test_specific_match_requires_the_right_scope_or_exact_echo(item, expected):
    rows = check(_prefix([item]))["matches"]
    assert [(r["diagnostic"], r["support"]) for r in rows] == ([(expected, "specific")] if expected else [])


def test_address_warning_still_matches_when_port_layer_is_another_open_question():
    history = _prefix([query(IP, err=BAD_IP)], [query(BOTH, err=BAD_IP)])
    (row,) = check(history)["matches"]
    assert row == {"issued": 2, "position": 1, "tool": "jq", "diagnostic": "jq_index", "support": "specific"}
    other = _prefix([query(IP, err=BAD_IP)], [query(BOTH, err=ITERATE)])
    assert not check(other)["matches"]
