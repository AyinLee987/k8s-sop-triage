"""Only a separately selected draft can change both a filter token and the end of a lookback."""

import json
from copy import deepcopy

import pytest

from triage import dispatch_budget, dispatch_draft, dispatch_review

_TOOL = "fetch_pod_logs"
_OPEN = {
    "namespace": "boutique",
    "pod_name": "frontend-private-preview",
    "filter": "private_event|warn",
    "exclude_filter": "noise",
    "start_time": "-60",
    "end_time": None,
    "limit": 10,
}
_OTHER = json.dumps({**_OPEN, "pod_name": "cartservice-private-preview"})


def _bad(**changes):
    args = {**_OPEN, "end_time": "null", **changes}
    token = args["filter"]
    return json.dumps(args).replace(json.dumps(token), token)


def _batch(*texts, label="pending"):
    calls = [
        {"id": f"private-{label}-{i}", "function": {"name": _TOOL, "arguments": text}}
        for i, text in enumerate(texts)
    ]
    return {"role": "assistant", "content": "private note", "tool_calls": calls}


def _history(text):
    earlier = _batch(
        text, json.dumps({**_OPEN, "pod_name": "checkoutservice-private-previous"}), label="earlier"
    )
    replies = [
        {"role": "tool", "tool_call_id": call["id"], "name": _TOOL, "content": "private reply"}
        for call in reversed(earlier["tool_calls"])
    ]
    return [earlier, *replies]


def _preview(messages, position=1):
    before = deepcopy(messages)
    draft = dispatch_draft.preview_lookback_pair(messages, position=position)
    assert messages == before
    assert "private" not in repr(draft) + json.dumps(draft.summary())
    return draft


def _no_draft(draft):
    assert draft.state != "ready" and not draft.positions and draft.message is None


@pytest.mark.parametrize("key,position,seconds", [("filter", 1, 900), ("exclude_filter", 2, 1)])
def test_only_selected_arguments_change_even_with_escaped_keys_and_irregular_whitespace(
    key, position, seconds
):
    args = {**_OPEN, "start_time": f"-{seconds}"}
    if key == "exclude_filter":
        args = {"end_time": None, **args, "filter": None}
    expected = (
        json.dumps(args, indent=2)
        .replace("\n", "\r\n")
        .replace('"end_time": ', '"end_\\u0074ime"\t:\n ')
        .replace('"boutique"', r'"boutiq\u0075e"')
        .replace(json.dumps(args[key]), "\t" + json.dumps(args[key]) + "  ")
    )
    broken = expected.replace(":\n null", ':\n "n\\u0075ll"').replace(json.dumps(args[key]), args[key])
    texts = [_OTHER]
    texts.insert(position - 1, broken)
    messages = [
        *_history(json.dumps({**_OPEN, "pod_name": "paymentservice-private-preview"})),
        _batch(*texts),
    ]
    before = deepcopy(messages)
    (notice,) = dispatch_review.plan(messages, static_checks=True).items
    assert (notice.summary["position"], notice.summary["reason"]) == (position, "invalid_json")
    draft = _preview(messages, position)
    assert draft.summary() == {"state": "ready", "positions": [position]}
    wanted = deepcopy(before[-1])
    wanted["tool_calls"][position - 1]["function"]["arguments"] = expected
    assert draft.message == wanted
    fixed = [*messages[:-1], draft.message]
    after = dispatch_review.plan(fixed, static_checks=True)
    assert after.state == "ready" and not after.items
    _no_draft(_preview(fixed, position))
    draft.message["tool_calls"][0]["function"].clear()
    assert messages == before


def test_two_edits_are_opt_in_and_neither_old_path_adopts_them():
    messages = [_batch(_bad())]
    assert _preview(messages).state == "ready"
    assert dispatch_budget.observe(messages).state == "none"
    for static in (False, True):
        _no_draft(dispatch_draft.prepare(messages, static_checks=static))
    _no_draft(dispatch_draft.preview_lookback_filter(messages, position=1))
    _no_draft(dispatch_draft.preview_open_log_end(messages, position=1))
    _no_draft(dispatch_draft.preview_log_at(messages, position=1, as_of="2026-01-02T00:00:00Z"))


@pytest.mark.parametrize("position", [True, "1", 1.0, 0, -1, 2, None])
def test_position_must_name_a_pending_call(position):
    assert _preview([_batch(_bad())], position) == dispatch_draft.Draft("invalid")


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({**_OPEN, "end_time": "null"}),
        _bad(end_time=None),
        _bad(end_time="null "),
        _bad(start_time="-901"),
        _bad(start_time="-0"),
        _bad(start_time=-5),
        _bad(start_time="-01"),
        _bad(limit=True),
        _bad(limit=101),
        _bad(namespace="elsewhere"),
        _bad(filter=""),
        _bad(filter="value|none"),
        _bad(filter="private_event", exclude_filter="PRIVATE"),
        _bad(exclude_filter="noise.*"),
        _bad().replace('"noise"', "noise"),
        _bad().replace('"limit": 10', r'"limit": 10, "end_\u0074ime": "null"'),
        _bad(arguments=json.dumps(_OPEN)),
        '{"arguments": ' + _bad() + "}",
        _bad().replace(', "limit": 10', ""),
    ],
)
def test_reject_partial_or_ambiguous_repairs(text):
    _no_draft(_preview([_batch(text)]))


@pytest.mark.parametrize(
    "sibling",
    [
        json.dumps(_OPEN),
        _bad(),
        _bad(end_time=None),
        json.dumps({**_OPEN, "end_time": "null"}),
        json.dumps({**_OPEN, "filter": ["unverified"]}),
        json.dumps({**_OPEN, "arguments": json.dumps(_OPEN)}),
        _bad(pod_name="cartservice-private-preview"),
    ],
)
def test_never_choose_between_competing_siblings(sibling):
    _no_draft(_preview([_batch(sibling, _bad())], 2))


def test_earlier_requests_also_veto_duplicates_despite_reversed_replies():
    restored = {**_OPEN, "exclude_filter": None}
    for prior in (
        restored,
        {k: v for k, v in restored.items() if k != "exclude_filter"},
        {k: v for k, v in restored.items() if k != "end_time"},
        {**restored, "arguments": json.dumps(restored)},
    ):
        messages = [*_history(json.dumps(prior)), _batch(_bad(exclude_filter=None))]
        assert dispatch_review.plan(messages, static_checks=True).state == "ready"
        _no_draft(_preview(messages))


def test_ambiguous_batch_or_incomplete_history_has_no_preview():
    _no_draft(_preview([_history(_OTHER)[0], _batch(_bad())]))
    message = _batch(_bad(), _OTHER)
    message["tool_calls"][1]["id"] = message["tool_calls"][0]["id"]
    _no_draft(_preview([message]))
