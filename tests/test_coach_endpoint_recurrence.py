"""Cross-check hint families, location evidence and frozen offers on synthetic receipts."""

import json
from copy import deepcopy

import pytest
from test_coach_followup import tag_history
from test_endpoint_dispatch import FIRST, SECOND, _filtered
from test_endpoint_query import BAD_IP, query
from test_endpoint_retry import GUARDED, PARTIAL
from test_query_comparison import COMPILE, ITERATE, entry
from test_query_visibility import PRIVATE
from test_tool_localization_query import _BAD_EXPR, _raw, _table
from test_trajectory_cost import SECRET

from triage import coach_experiment, coach_feedback, coach_recurrence

# Keep a distinct leak sentinel that can match a stored EndpointSlice.
_SLICE = PRIVATE.lower().replace("_", "-")


def _bad(expr=FIRST, name=_SLICE):
    return query(_filtered(expr, name), err=BAD_IP)


def _tagged(*batches):
    return tag_history(_raw(*batches))


def _check(raw, mode=coach_feedback.MODE):
    from triage import coach_endpoint_recurrence

    before = deepcopy(raw)
    view = coach_endpoint_recurrence.inspect(raw, mode=mode)
    assert raw == before and view["version"] == 1
    public = json.dumps(view, ensure_ascii=False, allow_nan=False)
    for token in (
        PRIVATE,
        _SLICE,
        SECRET,
        "jq_expr",
        "tool_call_id",
        "tool_coach_hint",
        ".items",
        ".metadata",
        "Cannot index",
        "Cannot iterate",
        "Read address strings",
        "root_causes",
        "boutique",
    ):
        assert token not in public
    # Preserve the chosen predecessor, including ties and original archive numbering.
    fields = ("call", "source", "turn", "visible_from", "code")
    original = coach_recurrence.inspect(raw, mode=mode)["rows"]
    expected = [r for r in original if r["source"] is not None and r["code"] in ("jq_index", "jq_iterate")]
    assert [tuple(r[f] for f in fields) for r in view["rows"]] == [
        tuple(r[f] for f in fields) for r in expected
    ]
    for row in view["rows"]:
        assert row["confirmed"] == sorted(set(row["confirmed"]))
        if (choice := row["dispatch"]) is not None:
            assert set(choice) == {"call", "turn", "status", "reason", "controls"}
            assert (choice["call"], choice["turn"]) == (row["call"], row["turn"])
    return view


@pytest.mark.parametrize("mode", coach_feedback.MODES)
def test_changed_name_returns_to_earlier_filter_without_reassigning_the_predecessor(mode):
    raw = _tagged([_bad()], [_bad(name=_SLICE + "-other")], [_bad(SECOND)])
    raw[coach_experiment.MODE] = mode
    view = _check(raw, mode)
    second, third = view["rows"]
    assert (second["source"], second["relation"], second["confirmed"]) == (1, "different_filter", [])
    assert (third["source"], third["relation"], third["confirmed"]) == (2, "different_filter", [1])
    assert third["dispatch"] == {"call": 3, "turn": 3, "status": "offer", "reason": "drop_ip", "controls": [1]}
    assert view["counts"]["slice_requests"] == 3 and view["counts"]["offers"] == 1


def test_later_dispatch_keeps_all_confirmed_calls_but_only_the_latest_controls():
    raw = _tagged([_bad()], [_bad(SECOND)], [_bad(FIRST.replace("hosts", "ips"))])
    raw["tool_calls"].reverse()
    rows = _check(raw)["rows"]
    assert [(r["call"], r["source"], r["confirmed"], r["dispatch"]["controls"]) for r in rows] == [
        (2, 3, [3], [3]),
        (1, 2, [2, 3], [2]),
    ]


def test_summary_counts_runs_independently_and_separates_selection_from_eligibility():
    from triage import coach_endpoint_recurrence

    views = [
        _check(_tagged([_bad()], [_bad(name=_SLICE + "-other")], [_bad(SECOND)])),
        _check(_tagged([_bad()], [_bad()])),
        _check(_tagged([_bad()])),
    ]
    total = coach_endpoint_recurrence.summarize(views)
    assert total["runs"] == 3 and total["slice_requests"] == total["jq_requests"] == 6
    assert total["recurrent_hints"] == 3 and total["by_relation"] == {"confirmed": 1, "different_filter": 2}
    assert total["confirmed_source"] == 1 and total["confirmed_any"] == 2
    assert total["confirmed_any_with_offer"] == total["offers"] == total["original_address_errors"] == 1


def test_parallel_siblings_are_never_each_others_sources_but_can_support_one_later_offer():
    raw = _tagged([_bad(), _bad(SECOND)], [_bad(FIRST.replace("hosts", "ips"))])
    raw["tool_calls"].reverse()
    (row,) = _check(raw)["rows"]
    assert (row["call"], row["source"], row["relation"]) == (1, 3, "confirmed")
    assert row["confirmed"] == row["dispatch"]["controls"] == [2, 3]
    assert row["dispatch"]["status"] == "offer"


def test_parallel_other_filter_can_win_the_family_tie_but_not_authorize_an_edit():
    (row,) = _check(_tagged([_bad(), _bad(name=_SLICE + "-other")], [_bad(SECOND)]))["rows"]
    assert (row["source"], row["relation"], row["confirmed"]) == (2, "different_filter", [1])
    assert row["dispatch"]["controls"] == [1]


@pytest.mark.parametrize("selector", ["label_selector", "field_selector"])
def test_changing_a_server_selector_does_not_transfer_location_evidence(selector):
    call = _bad(SECOND)
    later = call["result"]
    data = json.loads(later["data"])
    later["params"][selector] = data["scope"][selector] = PRIVATE
    later["data"] = json.dumps(data)
    (row,) = _check(_tagged([_bad()], [call]))["rows"]
    assert row["relation"] == "different_scope" and row["confirmed"] == []
    assert row["dispatch"]["status"] == "hold"


@pytest.mark.parametrize(
    "first,second,relation,confirmed",
    [
        (PARTIAL, PARTIAL.replace("members", "eps"), "unresolved", []),
        (PARTIAL, GUARDED, "ambiguous_prior", []),
        (GUARDED, PARTIAL, "ambiguous_current", []),
        (GUARDED, GUARDED.replace("members", "eps"), "confirmed", [1]),
    ],
)
def test_iteration_diagnostic_needs_a_single_possible_source_on_both_sides(first, second, relation, confirmed):
    raw = _tagged([query(first, err=ITERATE)], [query(second, err=ITERATE)])
    (row,) = _check(raw)["rows"]
    assert row["code"] == "jq_iterate"
    assert (row["relation"], row["confirmed"]) == (relation, confirmed)
    assert row["dispatch"]["status"] == "review"


def test_success_in_between_blocks_the_edit_even_when_the_old_error_later_recurs():
    success = query(_filtered(FIRST.replace(".ip", ""), _SLICE), [{"hosts": [PRIVATE]}])
    view = _check(_tagged([_bad()], [success], [_bad(SECOND)]))
    (row,) = view["rows"]
    assert (row["source"], row["relation"], row["confirmed"]) == (1, "confirmed", [1])
    assert row["dispatch"] == {
        "call": 3,
        "turn": 3,
        "status": "hold",
        "reason": "conflicting_controls",
        "controls": [2],
    }
    assert view["counts"]["offers"] == 0


def test_exact_repeat_is_confirmed_but_not_an_excuse_to_dispatch_a_duplicate():
    (row,) = _check(_tagged([_bad()], [_bad()]))["rows"]
    assert row["relation"] == "confirmed" and row["confirmed"] == [1]
    assert row["dispatch"]["reason"] == "original_collision"


def test_advance_offer_is_counted_even_when_the_reply_does_not_confirm_the_error():
    matched = _check(_tagged([_bad()], [_bad(SECOND)]))
    empty = _check(_tagged([_bad()], [query(_filtered(SECOND, _SLICE))]))
    assert matched["counts"]["offers"] == empty["counts"]["offers"] == 1
    assert matched["counts"]["original_address_errors"] == 1
    assert empty["counts"]["original_address_errors"] == 0
    assert len(matched["rows"]) == 1 and empty["rows"] == []


def test_delayed_first_reply_cannot_support_a_request_already_sent():
    raw = _tagged([_bad()], [_bad(SECOND)], [_bad(FIRST.replace("hosts", "ips"))])
    history = raw.pop("messages")
    history.insert(-1, history.pop(3))  # First reply arrives after the third request.
    raw["conversation_history"] = history
    raw["tool_calls"].reverse()
    (row,) = _check(raw)["rows"]
    assert (row["call"], row["source"], row["confirmed"]) == (1, 2, [2])
    assert row["dispatch"]["reason"] == "incomplete_batch"


def test_other_hint_families_produce_no_endpoint_recurrence():
    def group():
        return [_table(), entry(expr=_BAD_EXPR, error=COMPILE)]

    raw = _tagged(group(), group())
    assert coach_recurrence.summarize([coach_recurrence.inspect(raw)])["recurrent_calls"] == 2
    view = _check(raw)
    assert view["rows"] == [] and view["counts"]["slice_requests"] == 0


@pytest.mark.parametrize("damage", ["mode", "altered_receipt", "stripped_hint"])
def test_refuse_unverified_inputs_without_exposing_the_source(damage):
    from triage import coach_endpoint_recurrence

    raw = _tagged([_bad()], [_bad(SECOND)])
    if damage == "mode":
        raw[coach_experiment.MODE] = coach_feedback.ARGUMENT_MODE
    elif damage == "altered_receipt":
        raw["tool_calls"][-1]["result"]["data"] += PRIVATE
    else:
        raw["messages"][3] = _raw([_bad()])["messages"][3]
    before = deepcopy(raw)
    with pytest.raises(ValueError) as err:
        coach_endpoint_recurrence.inspect(raw)
    assert raw == before and PRIVATE not in str(err.value) and SECRET not in str(err.value)
