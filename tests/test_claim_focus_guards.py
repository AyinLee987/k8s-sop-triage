"""A visible failure must not silently narrow the scope of a competing latency claim."""

import json
from copy import deepcopy

import pytest
from test_frontend_failures import SECRET
from test_latency_sensitivity import case

PRIVATE = "private-context-never-export"


def _answer(raw, report):
    text = json.dumps(report, ensure_ascii=False)
    raw["result"] = raw["messages"][-1]["content"] = text


def base(card):
    """Two synthetic, distinct services and the exact body of each visible reply."""
    raw = case(card)
    report = json.loads(raw["result"])
    primary, secondary = report["root_causes"]
    primary["object"] = "productcatalogservice"
    secondary["object"] = "paymentservice" if card else "shippingservice"
    _answer(raw, report)
    replies = {m["tool_call_id"]: m["content"] for m in raw["messages"] if m["role"] == "tool"}
    for call in raw["tool_calls"]:
        call["result"]["data"] = replies[call["tool_call_id"]]
    return raw


def _project(raw):
    from triage import claim_focus

    original = deepcopy(raw)
    summary = claim_focus.project(raw)
    assert raw == original
    text = json.dumps(summary, ensure_ascii=False, allow_nan=False)
    item = json.loads(raw["result"])["root_causes"][1]
    for sensitive in (
        SECRET,
        PRIVATE,
        "frontend-abc",
        "2026-01-01T",
        "用户反馈：",
        item["cause"],
        item["explains"],
    ):
        assert sensitive not in text
    return summary["state"]


def _blocked(raw):
    assert _project(raw) in ("unchanged", "abstain")


@pytest.mark.parametrize("card", [True, False])
def test_even_eligible_inputs_are_read_only_and_do_not_export_report_text_or_ids(card):
    assert _project(base(card)) == "separated"


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("change", ["primary", "same_object", "two_services", "actions", "confirmed_effect"])
def test_competing_claims_or_existing_plans_prevent_separation(card, change):
    raw = base(card)
    report = json.loads(raw["result"])
    main, failure = report["root_causes"]
    target = failure["object"]
    if change == "primary":
        failure["role"] = "primary"
    elif change == "same_object":
        main["object"] = target
    elif change == "two_services":
        failure["object"] = f"{target}、frontend"
    elif change == "actions":
        report["actions"] = [{"target": target, "operation": PRIVATE}]
    else:
        report["explanation"] = f"复测确认 {target} 导致下单额外延迟 120 毫秒。"
    _answer(raw, report)
    _blocked(raw)


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("field", ["cause", "explains"])
def test_another_root_attributes_extra_checkout_latency_to_the_failure_service(card, field):
    raw = base(card)
    report = json.loads(raw["result"])
    main, failure = report["root_causes"]
    main[field] = f"{failure['object']} 导致下单额外延迟 120 毫秒。"
    _answer(raw, report)
    _blocked(raw)


def test_cart_errors_do_not_establish_an_unrelated_service():
    raw = base(False)
    report = json.loads(raw["result"])
    report["root_causes"][1]["object"] = "emailservice"
    _answer(raw, report)
    _blocked(raw)


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("damage", ["no_failure", "archive_only", "premature", "after_answer"])
def test_failure_must_be_seen_after_its_request_and_before_the_report(card, damage):
    raw = base(card)
    messages = raw["messages"]
    if damage in ("no_failure", "archive_only"):
        # The other call contains only a successful checkout.
        messages[2]["content"] = messages[4]["content"]
        if damage == "no_failure":
            raw["tool_calls"][0]["result"]["data"] = messages[2]["content"]
    elif damage == "premature":
        messages[1], messages[2] = messages[2], messages[1]
    else:
        messages.append(messages.pop(2))
    _blocked(raw)
