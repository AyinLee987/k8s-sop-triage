"""Synthetic visible requests. No incident files or tokenizer download."""

from collections import defaultdict
from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP, REQUIRED, query
from test_endpoint_retry import BOTH
from test_query_arguments import broken
from test_query_comparison import ITERATE
from test_table_columns import _service
from test_tool_coach_arguments import _prefix as args_prefix
from test_tool_coach_log import _pair
from test_tool_coach_query import _prefix

from scripts import tool_review_card as audit
from triage import tool_review_card as review


def test_same_exception_needs_other_projection_facts_without_copying_the_repair():
    address = _prefix([query(IP, err=BAD_IP)])
    mixed = _prefix([query(BOTH, err=BAD_IP)])
    before = deepcopy((address, mixed))
    brief = review.card(address, shapes=False)
    assert (
        brief
        == review.card(mixed, shapes=False)
        == {
            "version": 1,
            "issues": [{"tool": "jq", "diagnostic": "jq_index"}],
        }
    )
    a, b = (review.card(p)["issues"][0] for p in (address, mixed))
    assert (a["address_index"], a["endpoint_ports"], a["addresses_labeled_ready"]) == ("direct", None, True)
    assert (b["address_index"], b["endpoint_ports"], b["addresses_labeled_ready"]) == ("nested", "plain", False)
    assert (address, mixed) == before
    for messages in (address, mixed):
        text = review.prompt(messages)
        for hidden in (
            IP,
            BOTH,
            "jq_expr",
            "boutique",
            ".ip",
            "tool_call",
            "private",
            "issued",
            "visible_from",
            "action",
            "review_ready",
            "draft",
            "edits",
            "drop_ip",
            "slice_ports",
        ):
            assert hidden not in text


def test_both_parallel_issues_keep_request_order_in_one_prompt():
    prefix = _prefix([_service(), query(REQUIRED, err=ITERATE)])
    card = review.card(prefix)
    assert review.card(prefix[:-2]) is None
    assert [r["diagnostic"] for r in card["issues"]] == ["columns", "jq_iterate"]
    assert card["issues"][0]["projection"] == "service_columns"
    assert card["issues"][1]["endpoint_ports"] == "required"
    assert card == review.card(prefix[:-2] + prefix[-2:][::-1])
    assert review.prompt(prefix).count(review._INSTRUCTION) == 1
    assert review.card([*prefix, {"role": "assistant", "content": "later"}]) is None


def test_delayed_arrival_uses_newly_visible_replies_but_no_future_call():
    system, user, a, late, b, early = _prefix([_service()], [query(IP, err=BAD_IP)])
    now = [system, user, a, b, early]
    assert [r["tool"] for r in review.card(now)["issues"]] == ["jq"]
    assert [r["tool"] for r in review.card([*now, late])["issues"]] == ["table", "jq"]


@pytest.mark.parametrize(
    "kind,field", [("jq", "label_selector"), ("table", "label_selector"), ("table", "filter_pattern")]
)
def test_bare_values_and_call_identifiers_stay_private(kind, field):
    messages = args_prefix([kind])
    messages[2]["tool_calls"][0]["function"]["arguments"] = broken(kind, field)
    assert review.card(messages) == {
        "version": 1,
        "issues": [{"tool": kind, "diagnostic": "query_unquoted", "field": field, "already_requested": False}],
    }
    assert review.card(messages[:-1]) is None


def test_log_observation_contains_no_arguments_or_original_header():
    messages = list(_pair())
    result = review.card(messages)
    assert result and set(result["issues"][0]) == {"tool", "diagnostic", "field"}
    assert result["issues"][0]["tool"] == "logs"
    text = review.prompt(messages)
    assert "private" not in text and "shippingservice" not in text and "namespace" not in text


@pytest.mark.parametrize(
    "damage", ["mismatch", "duplicate", "parallel_argument", "alternative_result", "unknown_option"]
)
def test_ambiguous_batches_and_untyped_modes_do_not_become_prompts(damage):
    prefix = _prefix([_service()])
    assert review.prompt(prefix)
    shapes = True
    if damage == "mismatch":
        prefix[-1]["tool_call_id"] = "other"
    elif damage == "duplicate":
        prefix.append(deepcopy(prefix[-1]))
    elif damage == "parallel_argument":
        prefix[-2]["tool_calls"][0]["arguments"] = "{}"
    elif damage == "alternative_result":
        prefix[-1]["result"] = {"data": "different"}
    else:
        shapes = 1
    assert review.prompt(prefix, shapes=shapes) is None


def test_local_projection_records_all_conflicting_examples_and_respects_class_ties():
    assert audit._collisions(
        [
            ({"a": 1, "b": 2}, "act1"),
            ({"b": 2, "a": 1}, "act1"),
            ({"a": 1, "b": 2}, "act2"),
            ({"a": 1, "b": 2}, "act3"),
            ({"a": 3}, "act3"),
        ]
    ) == {
        "entries": 5,
        "distinct": 2,
        "conflicting_groups": 1,
        "conflicting_entries": 4,
        "minimum_disagreements": 2,
    }


def test_same_decision_and_instructions_in_all_four_arms():
    prefix = _prefix([_service(), query(BOTH, err=BAD_IP)])
    for msg in prefix:
        msg.setdefault("content", "")
        msg["reasoning_content"] = "never-copy-hidden"
    messages = [*prefix, {"role": "assistant", "content": "never-copy-after"}]
    sizes, rows = defaultdict(list), defaultdict(list)
    calls = []

    def count(text):
        assert text.startswith(review._INSTRUCTION + "\n")
        assert "never-copy" not in text
        calls.append(text)
        return len(text)

    assert audit._inspect(messages, count, sizes, rows) == (2, 1, 2)
    assert len(calls) == 4 and all(len(v) == 1 for v in sizes.values())
    assert set(sizes) == {"prefix", "affected", "basic", "shape"}
    assert all(len(entries) == 2 for entries in rows.values())
    assert calls[-1] == review.prompt(prefix)
    assert calls[-2] == review.prompt(prefix, shapes=False)


def test_resource_casing_accepted_by_endpoint_reader_preserves_structural_facts():
    mixed = _prefix([query(IP, err=BAD_IP, kind="EndpointSlices")])
    ordinary = _prefix([query(IP, err=BAD_IP)])
    assert review.card(mixed) == review.card(ordinary) is not None
