"""An explicit replay clock is private and cannot authorize an ordinary dispatch edit."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED, broken
from test_log_filter_dispatch import _batch, _request
from test_log_retry_order import _history
from test_table_dispatch import _prefix
from test_tool_preflight import _model
from test_trajectory_cost import result

from triage import dispatch_budget, dispatch_draft, dispatch_response, dispatch_review

_START = "2024-02-29T23:59:07Z"
_END = "2024-03-01T00:00:07Z"
_OPEN = {
    **FIXED,
    "start_time": "-60",
    "end_time": None,
    "filter": "private_timeout|warn",
    "exclude_filter": "probe",
}
_FIXED = {**_OPEN, "start_time": _START, "end_time": _END}


def _messages(*texts):
    return [_batch(*(_request(n, text) for n, text in enumerate(texts, 1)))]


def _input(field, params=_OPEN):
    if field == "end_time":
        return json.dumps({**params, "end_time": "null"})
    return broken(params, field)


def _preview(messages, position=1, as_of=_END):
    return dispatch_draft.preview_log_at(messages, position=position, as_of=as_of)


@pytest.mark.parametrize("field", ["end_time", "filter", "exclude_filter"])
@pytest.mark.parametrize(
    "as_of",
    [_END, "2024-03-01T05:45:07.000000000+05:45", "2024-02-29T16:00:07-08:00"],
)
def test_anchor_one_position_across_leap_day_without_reserializing(field, as_of):
    def encode(params):
        return (
            json.dumps(params, indent=2)
            .replace("\n", "\r\n")
            .replace('"start_time": ', '"start_\\u0074ime" :\t')
            .replace('"end_time": ', '"end_\\u0074ime" :\n  ')
            .replace('"boutique"', r'"boutiq\u0075e"')
        )

    text = encode(_OPEN).replace('"-60"', r'"\u002d60"')
    if field == "end_time":
        text = text.replace("null", r'"n\u0075ll"')
    else:
        text = text.replace(json.dumps(_OPEN[field]), _OPEN[field])
    sibling = _input("end_time", {**_OPEN, "limit": 72})
    messages = _messages(sibling, text, json.dumps({**_FIXED, "filter": "other"}))
    before = deepcopy(messages)
    draft = _preview(messages, 2, as_of)
    assert draft.summary() == {"state": "ready", "positions": [2]}
    expected = deepcopy(messages[-1])
    expected["tool_calls"][1]["function"]["arguments"] = encode(_FIXED)
    assert draft.message == expected
    (remaining,) = dispatch_review.plan([draft.message], static_checks=True).items
    assert remaining.summary["position"] == 1
    assert _preview([draft.message], 2) == dispatch_draft.Draft("unchanged")
    public = repr(draft) + json.dumps(draft.summary())
    for secret in ("private", _OPEN["pod_name"], as_of, _START, _END):
        assert secret not in public
    draft.message["tool_calls"][0]["function"].clear()
    assert messages == before


@pytest.mark.parametrize("field", ["end_time", "filter"])
@pytest.mark.parametrize("seconds", [1, 900])
def test_take_duration_from_request_and_clock_only_from_argument(field, seconds):
    params = {**_OPEN, "start_time": f"-{seconds}"}
    messages = _messages(_input(field, params))
    draft = _preview(messages, as_of="2025-01-01T00:00:00.0Z")
    assert draft.positions == (1,)
    assert json.loads(draft.message["tool_calls"][0]["function"]["arguments"]) == {
        **params,
        "start_time": "2024-12-31T23:59:59Z"
        if seconds == 1
        else "2024-12-31T23:45:00Z",
        "end_time": "2025-01-01T00:00:00Z",
    }


@pytest.mark.parametrize(
    "as_of",
    [
        None,
        True,
        1709251207,
        {},
        "now",
        "2024-03-01T00:00:07",
        "2024-03-01T00:00:07-00:00",
        "2024-03-01T00:00:07+14:01",
        "2024-03-01T00:00:07.000000001Z",
        "2024-03-01T00:00:07.1+01:00",
        "2023-02-29T00:00:07Z",
        "2024-03-01T00:00:60Z",
        "1970-01-01T00:01:00Z",  # The start would be epoch zero.
        _END + "\n",
    ],
)
def test_never_guess_round_or_truncate_a_clock(as_of):
    assert _preview(_messages(_input("filter")), as_of=as_of) == dispatch_draft.Draft(
        "invalid"
    )


@pytest.mark.parametrize("position", [True, 0, -1, 2, "1", 1.0, None])
def test_position_is_one_explicit_integer_in_a_valid_batch(position):
    assert _preview(_messages(_input("end_time")), position) == dispatch_draft.Draft(
        "invalid"
    )


def test_ambiguous_identity_or_missing_batch_is_invalid():
    messages = _messages(_input("filter"), _input("end_time"))
    messages[-1]["tool_calls"][1]["id"] = messages[-1]["tool_calls"][0]["id"]
    assert _preview(messages) == dispatch_draft.Draft("invalid")
    assert _preview([]) == dispatch_draft.Draft("invalid")


@pytest.mark.parametrize("field", ["filter", "end_time"])
@pytest.mark.parametrize("prior", [False, True])
@pytest.mark.parametrize("offset", [False, True])
@pytest.mark.parametrize("omit_default", [False, True])
def test_recheck_anchored_duplicate_in_sibling_or_history(
    field, prior, offset, omit_default
):
    params = {**_OPEN, "exclude_filter": None}
    other = {**_FIXED, "exclude_filter": None}
    if offset:
        other.update(
            start_time="2024-03-01T05:44:07.000+05:45",
            end_time="2024-02-29T16:00:07-08:00",
        )
    if omit_default:
        del other["exclude_filter"]
    current = _input(field, params)
    if prior:
        messages = _prefix([result(params=other)], [result(params=params)])
        messages[-1]["tool_calls"][0]["function"]["arguments"] = current
    else:
        messages = _messages(current, json.dumps(other))
    before = deepcopy(messages)
    assert _preview(messages) == dispatch_draft.Draft("held")
    assert messages == before


@pytest.mark.parametrize(
    "left,right",
    [
        ("-60", _END),
        (_END, "-60"),
        (_END, _START),  # Holmes swaps fully reversed absolute bounds.
    ],
)
def test_reject_an_already_determined_equivalent_interval(left, right):
    other = {**_FIXED, "start_time": left, "end_time": right}
    messages = _messages(_input("filter"), json.dumps(other))
    assert _preview(messages) == dispatch_draft.Draft("held")


@pytest.mark.parametrize(
    "other",
    [
        {**_FIXED, "start_time": "1709251147", "end_time": "1709251207"},
        {**_FIXED, "start_time": "1709251207", "end_time": "1709251147"},
        {**_FIXED, "start_time": "-60", "end_time": "1709251207"},
        {**_FIXED, "start_time": "1709251207", "end_time": "-60"},
        {**_FIXED, "start_time": "1709251147"},
        {**_FIXED, "arguments": _FIXED},
        {**_FIXED, "arguments": json.dumps(_FIXED)},
    ],
    ids=[
        "unix",
        "unix-reversed",
        "unix-relative",
        "relative-end",
        "unix-iso",
        "nested-object",
        "nested-text",
    ],
)
def test_prior_equivalent_query_blocks_a_replay_even_without_a_pending_peer(other):
    messages = _prefix([result(params=other)], [result(params=_OPEN)])
    messages[-1]["tool_calls"][0]["function"]["arguments"] = _input("end_time")
    before = deepcopy(messages)
    assert _preview(messages) == dispatch_draft.Draft("held")
    assert messages == before


@pytest.mark.parametrize("field", ["filter", "end_time"])
@pytest.mark.parametrize("prior", [False, True])
@pytest.mark.parametrize(
    "start,end",
    [
        ("-60", "2024-03-01T00:00:07.900Z"),
        ("2024-03-01T05:45:07.900+05:45", "-60"),
        ("1709251147", "2024-03-01T00:00:07.001Z"),
        ("2024-03-01T00:00:07.900Z", "2024-02-29T23:59:07.025Z"),
        ("+1709251147", "1709251207 "),
        ("1_709_251_147", "1709251207"),
    ],
)
def test_hold_possible_duplicate_under_default_integer_seconds(
    field, prior, start, end
):
    other = {**_FIXED, "start_time": start, "end_time": end}
    if prior:
        messages = _prefix([result(params=other)], [result(params=_OPEN)])
        messages[-1]["tool_calls"][0]["function"]["arguments"] = _input(field)
    else:
        messages = _messages(_input(field), json.dumps(other))
    before = deepcopy(messages)
    assert _preview(messages) == dispatch_draft.Draft("held")
    assert messages == before


@pytest.mark.parametrize(
    "missing", [("filter",), ("limit",), ("filter", "exclude_filter", "limit")]
)
@pytest.mark.parametrize("prior", [False, True])
def test_missing_optional_fields_only_veto_matching_null_defaults(missing, prior):
    opened = {**_OPEN, **dict.fromkeys(missing)}
    other = {k: v for k, v in _FIXED.items() if k not in missing}
    if prior:
        messages = _prefix([result(params=other)], [result(params=opened)])
        messages[-1]["tool_calls"][0]["function"]["arguments"] = _input(
            "end_time", opened
        )
    else:
        messages = _messages(_input("end_time", opened), json.dumps(other))
    assert _preview(messages) == dispatch_draft.Draft("held")
    # Omission cannot veto an explicitly supplied filter or positive limit.
    messages[-1]["tool_calls"][0]["function"]["arguments"] = _input("end_time")
    assert _preview(messages).state == "ready"


@pytest.mark.parametrize(
    "change",
    [
        {"start_time": "-60", "end_time": "2024-03-01T00:00:08.001Z"},
        {"start_time": "-61", "end_time": "2024-03-01T00:00:07.900Z"},
        {"start_time": "-60", "end_time": "-15"},
        {"start_time": "-60", "end_time": "1709251207.0"},
        {"start_time": "-60", "end_time": True},
        {"filter": "null"},
        {"limit": 867},
        {"exclude_filter": "other"},
    ],
)
def test_unrelated_query_cannot_veto_an_anchored_preview(change):
    messages = _messages(_input("end_time"), json.dumps({**_FIXED, **change}))
    assert _preview(messages).state == "ready"


@pytest.mark.parametrize("field", ["end_time", "filter"])
@pytest.mark.parametrize("pos", [1, 2])
def test_consider_only_current_batch_quote_previews_in_alias_check(field, pos):
    peer = {
        **_FIXED,
        "start_time": "2024-03-01T05:44:07+05:45",
        "end_time": "2024-03-01T05:45:07+05:45",
    }
    texts = [broken(peer)]
    texts.insert(pos - 1, _input(field))
    messages = _messages(*texts)
    before = deepcopy(messages)
    assert _preview(messages, pos) == dispatch_draft.Draft("held")
    assert messages == before
    texts[2 - pos] = broken({**peer, "limit": 28})
    assert _preview(_messages(*texts), pos).state == "ready"
    # A rejected past call wasn't dispatched with its hypothetical edit.
    history = _prefix([result(params=peer)], [result(params=_OPEN)])
    history[-1]["tool_calls"][0]["function"]["arguments"] = _input(field)
    previous = next(m for m in history if m.get("tool_calls"))
    previous["tool_calls"][0]["function"]["arguments"] = broken(peer)
    assert _preview(history).state == "ready"


def test_an_overlapping_but_distinct_window_is_not_the_same_request():
    other = {**_FIXED, "start_time": "2024-02-29T23:59:08Z"}
    messages = _messages(_input("end_time"), json.dumps(other))
    assert _preview(messages).positions == (1,)


@pytest.mark.parametrize(
    "field,moving",
    [
        ("filter", dispatch_draft.preview_lookback_filter),
        ("end_time", dispatch_draft.preview_open_log_end),
    ],
)
def test_recheck_new_time_subset_warning_after_selecting_the_clock(field, moving):
    # A wider previous window had zero rows left after time filtering.
    earlier = {**_FIXED, "start_time": "2024-02-29T23:59:00Z"}
    history, _ = _history(earlier, _OPEN)
    messages = history[:3]
    messages[-1]["tool_calls"][0]["function"]["arguments"] = _input(field)
    assert moving(messages, position=1).state == "ready"
    assert _preview(messages) == dispatch_draft.Draft("held")
    # One second later, the old empty page can no longer rule out all rows.
    assert _preview(messages, as_of="2024-03-01T00:00:08Z").state == "ready"


@pytest.mark.parametrize("field", ["filter", "end_time"])
def test_fixed_window_cannot_bypass_a_withheld_moving_preview(field):
    current = _input(field)
    messages = _messages(current, json.dumps(_OPEN))
    assert _preview(messages) == dispatch_draft.Draft("held")
    conflict = {**_OPEN, "exclude_filter": "TIMEOUT|WARN"}
    assert _preview(_messages(_input(field, conflict))) == dispatch_draft.Draft("held")


@pytest.mark.parametrize(
    "text",
    [
        broken(_OPEN, replacement=""),
        broken({**_OPEN, "end_time": "null"}),
        _input("end_time", {**_OPEN, "start_time": "-0"}),
        _input("end_time", {**_OPEN, "filter": ".*"}),
    ],
)
def test_no_missing_values_or_second_repair(text):
    assert _preview(_messages(text)) == dispatch_draft.Draft("held")


@pytest.mark.parametrize("text", [json.dumps(_OPEN), json.dumps(_FIXED), broken(FIXED)])
def test_ignore_valid_windows_and_ordinary_fixed_window_quote_edits(text):
    assert _preview(_messages(text)) == dispatch_draft.Draft("unchanged")


@pytest.mark.parametrize("field", ["end_time", "filter"])
def test_explicit_clock_is_not_a_dispatch_policy(field):
    messages = _messages(_input(field))
    before = deepcopy(messages)
    assert _preview(messages).state == "ready"
    assert dispatch_budget.observe(messages).state == "none"
    for static in (False, True):
        assert (
            dispatch_draft.prepare(messages, static_checks=static).state == "unchanged"
        )
    model = _model(messages[-1])
    assert (
        dispatch_response.prepare([], model, projections_only=False).state
        == "unchanged"
    )
    assert (
        dispatch_response.prepare_known_slice(
            [], model, api_version="discovery.k8s.io/v1"
        ).state
        == "unchanged"
    )
    assert messages == before
