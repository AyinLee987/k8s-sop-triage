"""Only synthetic request prefixes. No saved tool archive enters the decision."""

import json
from copy import deepcopy

import pytest
from test_endpoint_port_fields import need, page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_log_arguments import FIXED, SECRET, broken
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from triage import decision_recovery


def _collect(messages):
    before = deepcopy(messages)
    result = decision_recovery.collect(messages)
    assert messages == before
    text = json.dumps(result)
    for value in (SECRET, FIXED["pod_name"], "private", "tool_call", "boutique", ".items", "8080", "TCP"):
        assert value not in text
    return result


def test_two_failures_share_only_the_first_later_full_pages_even_with_reversed_replies():
    error = query(IP, err=BAD_IP)
    good = query(ADDRESS, OK)
    messages = _raw([error, good], [error], [good, good], [good])["messages"]
    # A parallel response and a pending request cannot supply a later observation.
    assert _collect(messages[:8]) == {}
    observed = {
        "state": "full",
        "issued": [4, 5],
        "pages": [{"issued": n, "ready_label": True} for n in (4, 5)],
        "visible_from": 4,
        "fields": ["addresses"],
        "missing": [],
    }
    assert _collect(messages) == {1: observed, 3: observed}


def test_different_partial_pages_stay_separate_until_one_page_proves_both_fields():
    messages = _raw(
        [query(need("{port,protocol}"), err=ITERATE)],
        [page(".port", [8080]), page("{protocol}", [{"protocol": "TCP"}])],
        [page("{protocol,port}", [{"port": 8080, "protocol": "TCP"}])],
    )["messages"]
    assert _collect(messages[:-2]) == {
        1: {
            "state": "partial",
            "issued": [2],
            "pages": [{"issued": 2, "ready_label": False}],
            "visible_from": 3,
            "fields": ["port_number"],
            "missing": ["protocol"],
        }
    }
    assert _collect(messages) == {
        1: {
            "state": "full",
            "issued": [4],
            "pages": [{"issued": 4, "ready_label": False}],
            "visible_from": 4,
            "fields": ["port_number", "protocol"],
            "missing": [],
        }
    }


def test_other_selection_empty_or_unverified_endpoint_rows_give_no_evidence():
    selected = ADDRESS.replace("|", '| select(.metadata.name=="other") |')
    peers = [query(selected, OK), query(ADDRESS), query(ADDRESS, OK)]
    messages = _raw([query(IP, err=BAD_IP)], peers)["messages"]
    messages[-4]["status"] = "error"
    assert _collect(messages) == {}


def _log_pages(*numbers, multi=False):
    return [{"issued": n, "shown": 1, "available": 1, "multiple_containers": multi} for n in numbers]


def test_log_recovery_requires_exact_arguments_and_keeps_first_visible_ties_in_issue_order():
    error, failure, changed, other, a, first, b, second, later, last, final = example(
        {"limit": 60}, {}, {}, {}
    )["messages"]
    a["tool_calls"].extend(b["tool_calls"])
    a["tool_calls"][0]["function"]["arguments"] = json.dumps(dict(reversed(list(FIXED.items()))))
    messages = [error, failure, changed, other, a, second, first, later, last, final]
    assert _collect(messages[:5]) == {}
    assert _collect(messages) == {
        1: {
            "state": "full",
            "issued": [3, 4],
            "pages": _log_pages(3, 4),
            "visible_from": 4,
            "fields": ["logs"],
            "missing": [],
        }
    }


@pytest.mark.parametrize("tool", ["logs", "endpoints"])
def test_a_delayed_failure_blocks_credit_for_requests_already_in_flight(tool):
    if tool == "logs":
        messages = example()["messages"]
        assert _collect(example(same_turn=True)["messages"]) == {}
    else:
        messages = _raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])["messages"][2:]
    req, failure, retry, reply, final = messages
    pause = {"role": "assistant", "content": SECRET}
    assert _collect([req, retry, failure, pause, reply, final]) == {}
    assert _collect([retry, reply, req, failure, final]) == {}


def test_a_new_prompt_and_a_tail_without_a_decision_do_not_resolve_an_old_failure():
    rows = example()["messages"]
    assert _collect(rows[:-1]) == {}
    assert _collect([*rows[:2], {"role": "user", "content": "new"}, *rows[2:]]) == {}


def test_later_issued_log_page_can_be_the_first_visible_recovery():
    req, failure, a, late, b, early, final = example({}, {})["messages"]
    pause = {"role": "assistant", "content": SECRET}
    assert _collect([req, failure, a, b, early, pause, late, final]) == {
        1: {
            "state": "full",
            "issued": [3],
            "pages": _log_pages(3),
            "visible_from": 4,
            "fields": ["logs"],
            "missing": [],
        }
    }


@pytest.mark.parametrize(
    "damage", ["missing", "ambiguous", "scope", "type", "empty", "echo", "footer", "status"]
)
def test_log_recovery_rejects_missing_values_changed_scope_and_unverified_pages(damage):
    first = broken(replacement="") if damage == "missing" else None
    patch = {"filter": "other text"} if damage == "scope" else {}
    messages = example(patch, first=first)["messages"]
    reply = messages[3]
    if damage == "ambiguous":
        messages[0]["tool_calls"][0]["params"] = {}
    elif damage == "type":
        messages[2]["tool_calls"][0]["function"]["arguments"] = json.dumps(
            {**FIXED, "limit": float(FIXED["limit"])}
        )
    elif damage == "empty":
        reply["content"] = reply["content"].replace(f"private-row-marker {SECRET} other text", "")
    elif damage == "echo":
        reply["content"] = reply["content"].replace(FIXED["filter"], "other text", 1)
    elif damage == "footer":
        reply["content"] = reply["content"].replace("Showing all 1 logs", "Showing all 2 logs")
    elif damage == "status":
        reply["status"] = "no_data"
    assert _collect(messages) == {}


def _rewrite(rows, replacement, *, multi=False):
    row = f"private-row-marker {SECRET} other text"
    text = rows[3]["content"]
    assert text.count(row) == 1
    text = text.replace(row, replacement)
    if multi:
        marker = "Total logs found before filtering:"
        text = text.replace(marker, "- Container(s): Multiple containers\n" + marker)
    rows[3]["content"] = text


@pytest.mark.parametrize("value", ["unrelated", "other", "other: text", "  "])
def test_valid_echo_filter_and_footer_cannot_supply_the_missing_log_text(value):
    rows = example()["messages"]
    _rewrite(rows, value)
    assert _collect(rows) == {}


@pytest.mark.parametrize("value", ["OTHER TEXT", SECRET.upper(), "2025-05-01T00:00:00Z other text"])
def test_one_matching_branch_suffices_and_an_application_clock_cannot_change_the_window(value):
    rows = example()["messages"]
    _rewrite(rows, value)
    assert _collect(rows)[1]["pages"] == _log_pages(2)


@pytest.mark.parametrize(
    "prefix,ok",
    [
        ("", False),
        ("app: ", True),
        (FIXED["pod_name"] + "/side-car: ", True),
        ("unrelated/app: ", False),
        ("bad label: ", False),
        ("N/A: ", False),
    ],
)
def test_aggregate_requires_a_recognized_container_on_every_line(prefix, ok):
    rows = example()["messages"]
    _rewrite(rows, prefix + "OTHER TEXT", multi=True)
    if ok:
        assert _collect(rows)[1]["pages"] == _log_pages(2, multi=True)
    else:
        assert _collect(rows) == {}


def test_a_container_name_cannot_supply_the_only_matching_branch():
    rows = example()["messages"]
    _rewrite(rows, SECRET + ": unrelated", multi=True)
    assert _collect(rows) == {}


@pytest.mark.parametrize("second,ok", [("OTHER TEXT", True), ("absent", False), ("other text skip", False)])
def test_second_row_must_also_match_and_survive_exclusion(second, ok):
    params = {**FIXED, "exclude_filter": "SKIP|omit"}
    rows = example(params, first=broken(params))["messages"]
    _rewrite(rows, "skip: other text\napp: " + second, multi=True)
    rows[3]["content"] = (
        rows[3]["content"]
        .replace("filtering: 1", "filtering: 2")
        .replace("Matched: 1", "Matched: 2")
        .replace(
            "Display: Showing all 1 logs",
            "  2. Exclude filter: 'SKIP|omit'\n     → Excluded: 0 logs\n     → Remaining: 2 logs\nDisplay: Showing all 2 logs",
        )
    )
    assert bool(_collect(rows)) == ok


def test_malformed_first_page_cannot_hide_a_later_matching_page():
    rows = example({}, {})["messages"]
    _rewrite(rows, "irrelevant")
    assert _collect(rows)[1]["pages"] == _log_pages(3)


def test_text_outside_the_literal_grammar_is_never_treated_as_a_match():
    params = {**FIXED, "filter": "(ab+)+$"}
    rows = example(params, first=broken(params))["messages"]
    _rewrite(rows, "abbb")
    assert _collect(rows) == {}
