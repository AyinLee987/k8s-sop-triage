"""Only a Service row verifiable against this request can change a GetQuote recommendation."""

from copy import deepcopy

import pytest
from test_cart_quote_coach import _exchange, base, history

from triage import quote_coach


def _source(mode, wrapped, *, correct=False, cid="candidate"):
    params, data = base()
    if correct:
        data["results"][0]["selector"]["app"] = "shippingservice"
    if mode == "label":
        params["label_selector"] = data["scope"]["label_selector"] = "app=private"
    if mode == "outside_row":
        data["results"].append({"name": "frontend", "selector": {"app": "frontend"}})
        data.update(matches_found=2, total_items_processed=2)
    expr = params["jq_expr"]
    predicate = {
        "outside_row": '.metadata.name|test("^shippingservice$")',
        "excluded": '.metadata.name|test("^paymentservice$")',
        "implicit": '.metadata.name|test("shipping")',
        "prefix": '.metadata.name|test("^shipping")',
        "suffix": '.metadata.name|test("service$")',
        "supported": '.metadata.name|test("^shippingservice$|^cartservice$")',
        "unsupported": '.metadata.name|test(".*")',
        "empty_branch": '.metadata.name|test("shipping|")',
        "other_name": '.metadata.name=="paymentservice"',
        "by_name": '.metadata.name=="shippingservice"',
    }.get(mode)
    if predicate:
        expr = expr.replace(".items[]", f".items[] | select({predicate})")
    params["jq_expr"] = "[" + expr + "]" if wrapped else expr
    if wrapped:
        data["results"] = [data["results"]]
        data["matches_found"] = 1
    return _exchange(params, data, cid)[:2]


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize(
    "mode",
    [
        "all",
        "excluded",
        "label",
        "outside_row",
        "implicit",
        "prefix",
        "suffix",
        "supported",
        "unsupported",
        "empty_branch",
        "other_name",
        "by_name",
    ],
)
@pytest.mark.parametrize("simultaneous", [True, False])
def test_unverifiable_selector_cannot_support_a_move_to_the_receiver(mode, wrapped, simultaneous):
    log, page = history()[:2]
    req, reply = _source(mode, wrapped)
    if simultaneous:
        log["tool_calls"].extend(req["tool_calls"])
        messages = [log, reply, page]
    else:
        messages = [log, page, req, reply]
    before = deepcopy(messages)
    note = quote_coach.advise(messages)
    assert messages == before
    if mode in {"excluded", "label", "outside_row", "unsupported", "empty_branch", "other_name"}:
        if simultaneous:
            assert note["action"] == "configuration" and not note["selector"]
        else:
            assert note is None
    else:
        assert note["action"] == "receiver"
        assert note["selector"] == [
            {
                "issued": 2,
                "turn": 1 if simultaneous else 2,
                "visible_from": 2 if simultaneous else 3,
                "app": "paymentservice",
                "ports": "not_projected",
            }
        ]
    assert "private" not in repr(note) + quote_coach.describe(note)


@pytest.mark.parametrize(
    "mode", ["excluded", "label", "outside_row", "unsupported", "empty_branch", "other_name", "supported"]
)
@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
def test_phantom_observation_cannot_create_a_false_version_conflict(mode, wrapped, reverse):
    first, a = _source("all", False, cid="earlier")
    second, b = _source(mode, wrapped, correct=True)
    first["tool_calls"].extend(second["tool_calls"])
    messages = [*history()[:2], first, *([b, a] if reverse else [a, b])]
    note = quote_coach.advise(messages)
    assert note["action"] == ("versions" if mode == "supported" else "receiver")
    assert [r["issued"] for r in note["selector"]] == ([2, 3] if mode == "supported" else [2])
    assert note["method_entry"] == note["receiver"] == "unknown"
