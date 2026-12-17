"""Only a possible projection may witness an endpoint field."""

import json

import pytest
from test_endpoint_projected_scope import _ADDR, _LABEL, _NAME, _where
from test_endpoint_query import BAD_IP, IP, query
from test_tool_localization_query import _raw

from triage import endpoint_groups, endpoint_progress, tool_followup


def _exercise(expr, rows, expected, *, predicate="", wrapped=False, together=False, selector=None):
    failed = query(_where(IP, predicate), err=BAD_IP)
    expr = _where(".items[]|{" + expr + "}", predicate)
    page = query("[" + expr + "]" if wrapped else expr, [rows] if wrapped else rows)
    for call in (failed, page):
        result = call["result"]
        data = json.loads(result["data"])
        data["total_items_processed"] = len(rows) if call is page else 0
        data["scope"]["field_selector"] = result["params"]["field_selector"] = selector
        result["data"] = json.dumps(data)
    raw = _raw([failed, page]) if together else _raw([failed], [page])
    for detailed in (True, False):
        (group,) = endpoint_groups.inspect(raw, detailed=detailed)["groups"]
        assert group["first_full"] == ([2] if expected else [])
    (status,) = tool_followup.audit(raw)["rows"]
    assert bool(status["followups"]) == (expected and not together)
    latest = endpoint_progress.at_decision(raw["messages"][:-1])
    if expected or together:
        (group,) = latest
        assert group["first_full"] == ([2] if expected else [])
    else:
        assert latest == []


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize(
    "predicate,count,selector,valid",
    [
        (_NAME, 1, None, True),
        (_NAME, 2, None, False),
        (_NAME + " or " + _NAME, 2, None, False),
        (_NAME + ' or .metadata.name=="blue"', 2, None, True),
        (_NAME + ' or .metadata.name=="blue"', 3, None, False),
        (_NAME + ' or .metadata.name=="blue"', 2, "metadata.name!=blue", False),
        (_NAME, 1, "metadata.name!=red", False),
        (_NAME, 1, "metadata.name=blue", False),
        ("", 2, "metadata.name=blue", False),
        ("", 1, "metadata.name=blue", True),
        (_NAME + " or " + _LABEL, 3, None, True),
    ],
)
def test_hidden_name_cannot_produce_extra_rows(wrapped, together, predicate, count, selector, valid):
    rows = [{"hosts": [f"192.0.2.{n + 1}"]} for n in range(count)]
    _exercise(_ADDR, rows, valid, predicate=predicate, wrapped=wrapped, together=together, selector=selector)


@pytest.mark.parametrize("n", [0, 1, 2, 3])
@pytest.mark.parametrize("reverse", [True, False])
def test_only_rows_without_a_possible_label_consume_a_name(n, reverse):
    rows = [{"hosts": ["192.0.2.1"], "app": "other" if i < n else "cart"} for i in range(3)]
    if reverse:
        rows.reverse()
    _exercise(_ADDR + ',app:.metadata.labels["app"]', rows, n <= 1, predicate=_NAME + " or " + _LABEL)


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize(
    "ready,valid",
    [
        ([False, True, None], True),
        ([True, False, None], False),
        ([0, True, None], False),
        ([False, 1, None], False),
        ([False, True, ""], False),
        ([False, True], False),
        ([False, True, None, None], False),
        (None, False),
    ],
)
def test_top_level_readiness_preserves_member_order_and_null(ready, valid, whole, together, wrapped):
    path = ".conditions" if whole else ".conditions.ready"
    expr = "x:[.endpoints[]?.conditions.ready],e:[.endpoints[]?|{a:.addresses,b:" + path + "}]"
    members = [{"a": ["192.0.2.1"], "b": {"ready": v} if whole else v} for v in (False, True, None)]
    _exercise(expr, [{"x": ready, "e": members}], valid, wrapped=wrapped, together=together)


@pytest.mark.parametrize("flags,valid", [([True], True), ([False], False), ([1], False), ([], False)])
def test_standalone_repeated_ready_arrays_match_one_another(flags, valid):
    expr = _ADDR + ",a:[.endpoints[]?.conditions.ready],b:[.endpoints[].conditions.ready]"
    _exercise(expr, [{"hosts": ["192.0.2.1"], "a": [True], "b": flags}], valid)


@pytest.mark.parametrize("count,valid", [(1, True), (2, False)])
def test_array_length_can_be_compared_to_endpoint_count_only(count, valid):
    row = {"hosts": ["192.0.2.1", "2001:db8::1"], "a": [True], "n": count}
    _exercise(_ADDR + ",a:[.endpoints[]?.conditions.ready],n:(.endpoints|length)", [row], valid)


@pytest.mark.parametrize("namespace", ["east", "west", None])
def test_hidden_name_with_separate_or_unknown_namespaces(namespace):
    error = query(_where(IP, _NAME), err=BAD_IP)
    ns = ",ns:.metadata.namespace" if namespace else ""
    rows = [{"hosts": ["192.0.2.1"], **({"ns": n} if namespace else {})} for n in ("east", namespace)]
    page = query(_where(".items[]|{" + _ADDR + ns + "}", _NAME), rows)
    for call in (error, page):
        result = call["result"]
        data = json.loads(result["data"])
        data["scope"]["namespace"] = result["params"]["namespace"] = None
        result["data"] = json.dumps(data)
    raw = _raw([error], [page])
    (group,) = endpoint_groups.inspect(raw, detailed=True)["groups"]
    assert group["first_full"] == ([] if namespace == "east" else [2])
    # The coaching view has a separate namespace allowlist.
    assert endpoint_progress.at_decision(raw["messages"][:-1]) == []


@pytest.mark.parametrize("flag", [True, False, None, 0, 1, "false", []])
def test_one_invalid_ready_value_cannot_certify_an_alternate_page(flag):
    expr = "e:[.endpoints[]?|{a:.addresses,b:.conditions.ready}]"
    _exercise(expr, [{"e": [{"a": ["192.0.2.1"], "b": flag}]}], flag is None or type(flag) is bool)
