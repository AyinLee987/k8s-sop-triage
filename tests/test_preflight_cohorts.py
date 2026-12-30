"""R305. Resource lookup errors and malformed requests cannot be conflated."""

import json

import pytest
from test_query_comparison import entry
from test_tool_localization_query import _raw

from scripts import pilot_tool_receipts as obs
from scripts import preflight_cohorts as p


@pytest.mark.parametrize(
    ("tool", "error"),
    [
        ("jq", "Unable to find resource kind"),
        ("table", 'error: the server doesn\'t have a resource type ""'),
    ],
)
def test_unparsed_query_needs_an_empty_archive_and_explicit_empty_target(tool, error):
    raw = _raw([entry(tool, error=error)])
    history = raw["messages"]
    request = history[2]["tool_calls"][0]
    call = raw["tool_calls"][0]
    result = call["result"]
    data = json.loads(result["data"])
    if tool == "jq":
        data["total_items_processed"] = 0
    else:
        data["header"] = None
    result["data"] = json.dumps(data)
    request["function"]["arguments"] = "{"
    reply = history[3]
    meta = {k: call[k] for k in ("tool_name", "tool_call_id")}
    reply["content"] = "tool_call_metadata=" + json.dumps(meta) + result["data"]
    with pytest.raises(ValueError):
        obs.receipt(call, request, reply)
    result["params"] = {}
    assert obs.receipt(call, request, reply)["outcome"] == "missing_parameter"
    request["function"]["arguments"] = "{}"
    assert obs.receipt(call, request, reply)["outcome"] != "missing_parameter"
    with pytest.raises(ValueError):
        obs._query(
            call["tool_name"],
            json.dumps({**data, "stderr": "Unable to find resource kind Foo"}),
            unparsed=True,
        )


def test_invalid_selector_inside_a_quoted_value_is_not_a_diagnostic():
    text = 'Error from server (BadRequest): Unable to find "field: invalid selector: example"'
    raw = _raw([entry("table", error=text)])
    assert obs.audit(raw["messages"], raw["tool_calls"])[0]["outcome"] == "unresolved"


def test_cross_cohort_tradeoff_and_replay():
    result = p.verified()
    for key, n, targets, a, b, e in (
        ("pilot", 18, 17, 6, 12, 12),
        ("learn", 24, 13, 8, 7, 11),
    ):
        group = result[key]
        assert (
            sum(group["outcome"].values())
            == group["calls"]
            == sum(group["link"].values())
        )
        assert group["equal_on"] == n and group["affected"] == targets
        summary = group["summary"]
        assert [
            summary[k]["first"]["exact"] for k in ("original", "log_once", "explicit")
        ] == [a, b, e]
        assert summary["explicit"]["tally"]["not_rejected"] == 0
        assert summary["local_all"] == summary["log_all"]
        assert all(k in group["cases"] for k in p.priority.verified()[key])
