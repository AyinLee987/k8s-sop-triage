"""Explicit false and unset readiness cannot be separated in the historical two groups."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import query
from test_tool_localization_query import _raw

from scripts import drift_ready_groups as audit
from scripts import ready_group_controls as lab
from triage import readiness_groups as check


def _call(mode="groups", case="false", *, expr=None, mutate=None):
    rows = [lab.expected(item)[mode] for item in lab.fixture(case)]
    if mutate:
        mutate(rows[0])
    call = query(expr or lab._PROGRAMS[mode], rows)
    data = json.loads(call["result"]["data"])
    data["total_items_processed"] = len(rows)
    call["result"]["data"] = json.dumps(data)
    return call


def _inspect(call):
    h = _raw([call])["messages"]
    return check.inspect(h[2]["tool_calls"][0], h[3])


@pytest.mark.parametrize("mode", ["groups", "count"])
@pytest.mark.parametrize("case", ["false", "missing_conditions", "null", "missing_flag", "true"])
def test_address_count_bounds_and_zero_address_slice(mode, case):
    yes = 3 if case == "true" else 1
    counts = _inspect(_call(mode, case))
    assert counts.summary() == {
        "form": mode,
        "rows": 3,
        "explicit_true": yes,
        "other": 4 - yes,
        "explicit_false_min": 0,
        "explicit_false_max": 4 - yes,
    }
    if case.startswith("missing") or case == "null":
        assert counts == _inspect(_call(mode, "false"))
    assert not any(token in str(counts) for token in ("ship", "192.0.", "cart"))


def test_partial_truth_and_api_views_differ_for_omission_but_never_reclassify_false():
    marked = lab.expected(lab.fixture("false")[0])
    missing = lab.expected(lab.fixture("missing_flag")[0])
    assert marked["count"] == missing["count"] == {"service": "cart", "yes": 1, "other": 2}
    assert len(marked["groups"]["other"]) == 1
    assert marked["groups"] == missing["groups"]
    assert marked["three"]["no"] == missing["three"]["unset"] == [["192.0.2.2", "192.0.2.3"]]
    assert marked["api"]["defaulted"] == [["192.0.2.1"]]
    assert missing["api"]["defaulted"] == [["192.0.2.1"], ["192.0.2.2", "192.0.2.3"]]
    assert _inspect(_call("api")) is None and _inspect(_call("three")) is None


@pytest.mark.parametrize(
    "change",
    [
        ("!= true", "== true"),
        ("!= true", "!= false"),
        ("!= true", "! = true"),
        ("== true", "= = true"),
        (".conditions.ready", ".conditions.r eady"),
        (".items[]", '.items[] | select(.metadata.name=="test")'),
        ("yes:", "other:"),
        ("service:", "other:"),
        ("service:", "x:.ports, service:"),
        ("service-name", "service-type"),
        (".addresses]", ".addresses[0]]"),
        ("[.endpoints[]?", "[.endpoints[]? | select(.terminating != true)"),
    ],
)
def test_no_keyword_matching_or_partial_predicate_support(change):
    expr = lab._GROUPS.replace(*change)
    assert _inspect(_call(expr=expr)) is None


def test_map_by_expression_not_by_field_title_or_position():
    expr = lab._GROUPS.replace("yes:", "a:").replace("other:", "yes:").replace("a:", "other:")
    call = _call(expr=expr)
    data = json.loads(call["result"]["data"])
    for row in data["results"]:
        row["yes"], row["other"] = row["other"], row["yes"]
    call["result"]["data"] = json.dumps(data)
    assert _inspect(call) == _inspect(_call())


@pytest.mark.parametrize(
    "mode,other",
    [
        ("count", True),
        ("count", -1),
        ("count", 1.5),
        ("count", "1"),
        ("groups", False),
        ("groups", [None]),
        ("groups", [[]]),
        ("groups", ["192.0.2.1"]),
        ("groups", [[""]]),
        ("groups", [["192.0.2.2", None]]),
    ],
)
def test_malformed_result_does_not_imply_zero(mode, other):
    assert _inspect(_call(mode, mutate=lambda row: row.update(other=other))) is None


@pytest.mark.parametrize(
    "problem", ["missing", "extra", "api", "wrong_count", "bad_id", "mismatch", "error", "role"]
)
def test_receipt_must_be_complete_and_linked(problem):
    call = _call()
    data = json.loads(call["result"]["data"])
    if problem == "missing":
        del data["results"][0]["other"]
    if problem == "extra":
        data["results"][0]["extra"] = "private"
    if problem == "api":
        data["scope"]["api_version"] = "other/v1"
    if problem == "wrong_count":
        data["total_items_processed"] += 1
    call["result"]["data"] = json.dumps(data)
    h = _raw([call])["messages"]
    req = h[2]["tool_calls"][0]
    reply = h[3]
    if problem == "bad_id":
        reply["tool_call_id"] = "other"
    if problem == "mismatch":
        req["function"]["arguments"] = req["function"]["arguments"].replace("yes:", "different:")
    if problem == "error":
        reply["error"] = "partial"
    if problem == "role":
        reply["role"] = "user"
    assert check.inspect(req, reply) is None


def test_archive_is_bound_by_identity_not_call_order():
    raw = _raw([_call("count"), _call("groups"), query(".items[]", [])])
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    totals = audit.audit(raw["messages"], raw["tool_calls"])
    assert totals["slice_queries"] == 3 and totals["outside_pattern"] == 1
    assert totals["verified"] == totals["other_nonempty"] == 2
    assert totals["count_other"] == totals["groups_other"] == 3
    assert raw == before
    raw["tool_calls"][1]["result"]["data"] = "{}"
    with pytest.raises(ValueError):
        audit.audit(raw["messages"], raw["tool_calls"])
