"""Synthetic, model-visible timing tests for verified coach feedback."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import KEY, MODE, tagged
from test_coach_feedback import _tag
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_log_arguments import ERR, FIXED, META, SECRET, broken, trace
from test_query_comparison import SELECTOR, entry
from test_query_visibility import PRIVATE
from test_tool_localization_query import _raw, _table
from test_trajectory_cost import SECRET as PRIVATE_ID

from triage import coach_experiment
from triage import coach_feedback as feedback


def tag_history(raw):
    """Return a fresh synthetic v4 experiment, tagging only eligible visible replies."""
    raw = deepcopy(raw)
    raw.setdefault("prompt_version", "v4")
    raw[KEY] = MODE
    history = raw.get("messages", raw.get("conversation_history"))
    requests = {}
    for message in history:
        if message["role"] == "assistant":
            for request in message.get("tool_calls") or ():
                requests[request["id"]] = request
        elif message["role"] == "tool":
            request = requests[message["tool_call_id"]]
            if note := feedback.hint(request, message):
                message.update(_tag(message, note))
    if "messages" in raw and "conversation_history" in raw:
        raw["conversation_history"] = deepcopy(history)
    return raw


def _private(text):
    for value in (
        PRIVATE_ID,
        SECRET,
        PRIVATE,
        "shippingservice-x",
        "SYNTH_1",
        "tool_call_id",
        "tool_call_metadata",
        "2025-01-01",
        "Invalid JSON",
        "Read address strings",
        ".items",
        "Cannot index",
        "invalid array",
        "private-filter",
        "private-body",
        "root_causes",
        "tool_coach_hint",
        "fetch_pod_logs",
        "boutique",
    ):
        assert value not in text


def _audit(raw):
    from triage.coach_followup import audit

    before = deepcopy(raw)
    error, count = coach_experiment.check(raw, MODE)
    assert error is None
    view = audit(raw)
    assert raw == before
    _private(json.dumps(view, allow_nan=False))
    assert view.keys() == {"version", "turns", "calls", "hints", "later_calls", "shared_calls", "rows"}
    assert view["hints"] == count == len(view["rows"])
    assert view["calls"] == len(raw["tool_calls"])
    assert view["turns"] == sum(
        m["role"] == "assistant" for m in raw.get("messages", raw.get("conversation_history"))
    )
    for row in view["rows"]:
        assert row.keys() == {
            "call",
            "turn",
            "visible_from",
            "code",
            "action",
            "next",
            "earlier",
            "later",
            "evidence_state",
        }
        for match in row["later"]:
            assert match.keys() == {
                "call",
                "turn",
                "visible_from",
                "repeat",
                "same_error",
                "same_preview",
                "evidence",
                "outer_status",
            }
            assert match["outer_status"] in {"success", "error", "no_data", "unknown"}
            assert all(type(match[key]) is bool for key in ("repeat", "same_error", "same_preview"))
    return view


def _one(raw):
    (row,) = _audit(tag_history(raw))["rows"]
    return row


def _events(row):
    return [
        (m["call"], m["turn"], m["visible_from"], m["repeat"], m["same_error"], m["same_preview"])
        for m in row["later"]
    ]


def test_invalid_or_unassigned_history_raises_one_fixed_error_without_contents():
    from triage.coach_followup import audit

    ordinary = _raw([query(IP, err=BAD_IP)])
    corrupt = tagged()
    corrupt["messages"][3]["content"] = corrupt["messages"][3]["content"].replace("Invalid JSON", SECRET)
    archive = tagged()
    archive["tool_calls"][0]["result"]["data"] += PRIVATE
    errors = set()
    for raw in [
        ordinary,
        _raw(),
        {**ordinary, KEY: MODE},
        tagged() | {KEY: SECRET},
        corrupt,
        archive,
        tagged() | {"num_compactions": 1},
        tagged() | {"coach_hint_count": 3},
        tagged() | {"conversation_history": ordinary["messages"]},
    ]:
        before = deepcopy(raw)
        with pytest.raises(ValueError) as exc:
            audit(raw)
        assert raw == before
        errors.add(str(exc.value))
    (message,) = errors
    assert message.strip()
    _private(message)


@pytest.mark.parametrize("tools", [False, True])
def test_observed_zero_is_distinct_from_an_unassigned_record(tools):
    raw = _raw([query(ADDRESS, OK)]) if tools else _raw()
    view = _audit(tag_history(raw))
    assert view["rows"] == [] and view["hints"] == 0


def test_reversed_archive_orders_tied_hints_by_call_and_each_matches_only_its_tool():
    raw = tagged()
    raw["tool_calls"].reverse()
    raw["conversation_history"] = raw.pop("messages")
    log, jq, table = _audit(raw)["rows"]
    assert [(r["call"], r["code"], r["next"]) for r in (log, jq, table)] == [
        (2, "log_unquoted", "other_tools"),
        (3, "jq_index", "same_tool"),
        (4, "columns", "other_tools"),
    ]
    assert all((r["turn"], r["visible_from"], r["action"]) == (1, 2, "preview") for r in (log, jq, table))
    assert not log["later"] and not table["later"]
    assert _events(jq) == [(1, 2, 3, False, False, True)]


@pytest.mark.parametrize(
    "next_turn,choice",
    [
        ([], "no_tools"),
        ([entry("table", rows=1)], "other_tools"),
        ([entry(rows=1)], "same_tool"),
        ([entry("table", rows=1), entry(rows=1)], "same_tool"),
    ],
)
def test_first_visible_decision_is_not_retroactively_changed_by_a_later_preview(next_turn, choice):
    row = _one(_raw([query(IP, err=BAD_IP)], next_turn, [query(ADDRESS, OK)]))
    assert row["next"] == choice and row["earlier"] == []
    assert _events(row) == [(len(next_turn) + 2, 3, 4, False, False, True)]


def test_parallel_preview_is_prior_to_hint_even_when_reply_arrives_after_it():
    raw = _raw([query(ADDRESS, OK), query(IP, err=BAD_IP)])
    row = _one(raw)
    assert row["next"] == "final" and row["earlier"] == [1] and row["later"] == []


def test_delayed_hint_groups_by_arrival_and_only_counts_new_requests_from_visibility():
    raw = _raw(
        [query(IP, err=BAD_IP)],
        [query(ADDRESS, OK), query(IP, err=BAD_IP)],
        [query(ADDRESS, OK)],
        [query(ADDRESS, OK)],
    )
    # The reply to call 1 arrives after the decision on turn 3. Call 3 is an
    # independent hint. Both hints are visible at the decision on turn 4.
    messages = raw["messages"]
    messages.insert(-3, messages.pop(3))
    early, delayed = _audit(tag_history(raw))["rows"]
    assert (early["call"], early["turn"], early["visible_from"], early["earlier"]) == (3, 2, 3, [2])
    assert (delayed["call"], delayed["turn"], delayed["visible_from"], delayed["earlier"]) == (1, 1, 4, [2, 4])
    assert _events(early) == [(4, 3, 4, False, False, True), (5, 4, 5, False, False, True)]
    assert _events(delayed) == [(5, 4, 5, False, False, True)]


def test_repeated_request_with_another_verified_hint_code_or_no_hint_is_not_the_same_error():
    bad = _table(label_selector="private-filter")
    other = _table(label_selector="private-filter", error=SELECTOR)
    clean = _table(label_selector="private-filter", error=None)
    raw = _raw([bad], [bad, bad], [other], [clean])
    raw["tool_calls"].reverse()
    fn = raw["messages"][4]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps(json.loads(fn["arguments"]), sort_keys=True, indent=2)
    first, second, third, last = _audit(tag_history(raw))["rows"]
    assert [(r["call"], r["code"]) for r in (first, second, third, last)] == [
        (5, "columns"),
        (3, "columns"),
        (4, "columns"),
        (2, "selector"),
    ]
    assert first["action"] == "manual"
    assert _events(first) == [
        (3, 2, 3, True, True, False),
        (4, 2, 3, True, True, False),
        (2, 3, 4, True, False, False),
        (1, 4, 5, True, False, False),
    ]
    assert _events(second) == _events(third) == _events(first)[2:]


@pytest.mark.parametrize("missing", [False, True])
def test_invalid_log_json_repeats_only_on_identical_wire_arguments(missing):
    first = broken(replacement="" if missing else None)
    later = [
        ("error", args, META.replace('"0"', f'"{i}"') + ERR + ":\n\n")
        for i, args in enumerate([" " + first, first], 1)
    ]
    raw = trace(first, later=later)
    initial, different, repeat = _audit(tag_history(raw))["rows"]
    assert initial["action"] == ("manual" if missing else "preview")
    assert initial["code"] == ("log_missing_value" if missing else "log_unquoted")
    assert _events(initial) == [(3, 3, 4, True, True, False)]
    assert not different["later"] and not repeat["later"]


@pytest.mark.parametrize(
    "change", ["extra", "missing", "float", "bool", "different", "duplicate", "other_tool"]
)
def test_preview_requires_complete_typed_object_and_same_tool_even_for_equivalent_numbers(change):
    params = FIXED | {"limit": 1}
    altered = dict(params)
    if change == "extra":
        altered["extra"] = None
    elif change == "missing":
        del altered["exclude_filter"]
    elif change == "float":
        altered["limit"] = 1.0
    elif change == "bool":
        altered["limit"] = True
    elif change == "different":
        altered["limit"] = 2
    raw = trace(
        broken(params), later=[("success", altered, "private-body"), ("success", params, "private-body")]
    )
    if change == "duplicate":
        fn = raw["messages"][2]["tool_calls"][0]["function"]
        fn["arguments"] = '{"limit":1,' + fn["arguments"][1:]
    elif change == "other_tool":
        raw["messages"][2]["tool_calls"][0]["function"]["name"] = raw["tool_calls"][1]["tool_name"] = PRIVATE
    # The reordered request is still a match even when its reply contains no results.
    raw["messages"][4]["tool_calls"][0]["function"]["arguments"] = json.dumps(
        dict(reversed(list(params.items())))
    )
    raw["tool_calls"][2]["result"]["status"] = "no_data"
    row = _one(raw)
    assert row["next"] == ("other_tools" if change == "other_tool" else "same_tool")
    assert _events(row) == [(3, 3, 4, False, False, True)]
    assert row["later"][0]["outer_status"] == "no_data"


def test_earlier_preview_in_another_turn_is_not_a_followup_even_if_its_reply_arrives_last():
    raw = _raw([query(ADDRESS, OK)], [query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(3))
    row = _one(raw)
    assert row["earlier"] == [1]
    assert _events(row) == [(3, 3, 4, False, False, True)]


def test_replies_arriving_together_sort_hints_by_original_turn_before_archive_number():
    raw = _raw([query(IP, err=BAD_IP)], [_table()])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(3))
    raw["tool_calls"].reverse()
    rows = _audit(tag_history(raw))["rows"]
    assert [(r["call"], r["turn"], r["visible_from"], r["next"]) for r in rows] == [
        (2, 1, 3, "final"),
        (1, 2, 3, "final"),
    ]
