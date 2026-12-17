"""Never refresh a port comparison by combining a new read with a stale peer."""

import json
from copy import deepcopy

import pytest
from test_caller_comparison import _history, _pages, _pending
from test_cart_slice_draft import _logs
from test_decision_correction import _walk
from test_endpoint_overlap_review import _exchange
from test_service_decision import _batch

from triage import log_retry, port_recheck

_END = {"role": "assistant", "content": "pending"}


def _again(
    *sides, tag="next", wrapped=False, change="", compact=False, damaged="", side="service", reverse=False
):
    slices, service, rows = _pages(wrapped=wrapped)
    spec = service[1]["results"][0]
    if change in ("slice", "both"):
        rows[1]["slicePorts"][0]["port"] += 1
    if change in ("service", "both"):
        spec["ports"][0]["targetPort"] += 1
    if change == "selector":
        spec["selector"]["app"] = "cartservice"
    if change == "unknown":
        rows[1]["members"][0]["ready"] = None
    pairs = []
    for i, which in enumerate(sides or ("slice", "service")):
        params, data = deepcopy(slices if which == "slice" else service)
        if compact:
            params = {k: v for k, v in params.items() if v is not None}
        mode = damaged if which == side else ""
        cid = f"private-{tag}-{i}"
        if which == "other" or mode == "query":
            params["jq_expr"] += " "
        if mode == "namespace":
            params["namespace"] = "other"
        if mode == "empty_select":
            params["label_selector"] = ""
        if mode == "extra_key":
            params["extra"] = None
        if mode == "scope":
            data["scope"]["namespace"] = "other"
        if mode == "api":
            data["scope"]["api_version"] = "v2"
        if mode == "count":
            data["matches_found"] += 1
        if mode == "empty":
            data.update(results=[], matches_found=0, total_items_processed=0)
        if mode == "bad":
            if which == "slice":
                data["results"][1]["slicePorts"][0]["port"] = True
            else:
                data["results"][0]["ports"][0]["targetPort"] = "invalid"
        req, reply, _ = _exchange(params, data, cid)
        if mode == "invalid":
            req["tool_calls"][0]["function"]["arguments"] = "?"
        if mode == "repeat":
            reply["content"] = reply["content"][: -len(json.dumps(data))] + log_retry.REPEAT_TEXT + ":\n\n"
        if mode == "echo":
            # The actual compact request did not include this key.
            changed = {**params, "label_selector": None}
            reply = _exchange(changed, data, cid)[1]
        if mode == "wrong_echo":
            reply = _exchange({**params, "kind": "other"}, data, cid)[1]
        if mode == "wrong_id":
            reply["tool_call_id"] = "private-wrong"
        if mode in ("error", "no_data"):
            reply["status"] = mode
        if mode == "outer":
            reply["error"] = "private"
        if mode == "code":
            reply["return_code"] = 1
        pairs.append((req, reply))
    batch = _batch(*pairs)
    if reverse:
        batch[1:] = reversed(batch[1:])
    return batch


def _check(messages, issued=1):
    before = deepcopy(messages)
    note = port_recheck.review(messages, issued=issued)
    assert before == messages
    for raw in (
        "private",
        "192.0.2",
        "shippingservice",
        "50051",
        "jq_expr",
        "TCP",
        "tool_call",
        log_retry.REPEAT_TEXT,
    ):
        assert raw not in repr(note)
    return note


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("change", ["slice", "service", "both", "selector", "unknown", ""])
def test_refresh_tracks_changed_observations_and_call_coordinates(first, reverse, compact, change):
    original = _history(*_pages()[:2], first=first, reverse=not reverse)
    sides = ("service", "slice") if first else ("slice", "service")
    new = _again(*sides, reverse=reverse, compact=compact, change=change)
    source = 1 if first else 2
    pending = _check(original + new[:1], source)
    assert pending == {
        "source": {"slice": source, "service": 3 - source},
        "pending": {"slice": [5 - source], "service": [2 + source]},
        "last": None,
    }
    result = _check(original + new + [_END], source)
    assert result["source"] == pending["source"] and result["pending"] == {"service": [], "slice": []}
    last = result["last"]
    assert last["state"] == "compared" and (last["turn"], last["visible_from"]) == (2, 3)
    observed = last["comparison"]
    assert observed["slice_issued"] == 5 - source and observed["service_issued"] == 2 + source
    assert observed["turn"] == 2 and observed["visible_from"] == 3
    assert observed["selector_differs"] == (change == "selector")
    assert observed["mapping_differs"] == (change in ("service", "both"))
    assert observed["state"] == (
        "different" if change in ("slice", "service") else "no_witness" if change == "unknown" else "matched"
    )
    # A later unrelated observation does not reset the actual visibility turn.
    assert _check(original + new + _again("other", tag="more") + [_END], source) == result


@pytest.mark.parametrize("side", ["slice", "service"])
@pytest.mark.parametrize(
    "mode",
    [
        "error",
        "outer",
        "code",
        "no_data",
        "repeat",
        "empty",
        "scope",
        "count",
        "api",
        "bad",
        "echo",
        "wrong_echo",
    ],
)
def test_refusal_or_incomplete_new_evidence_never_reuses_original_pair(side, mode):
    history = _history(*_pages()[:2]) + _again(change="slice")
    latest = _again(tag="later", side=side, damaged=mode, compact=True)
    last = _check(history + latest + [_END])["last"]
    assert last["turn"] == 3 and last["comparison"] is None
    # Compact slices require an explicit v1 scope before restoring either selector.
    if mode == "api" and side == "slice":
        assert last[side][0]["state"] == "unverified"
    layout_only = mode == "bad" or (mode == "api" and side == "service")
    assert last["state"] == ("unverified" if layout_only else "missing_evidence")
    if mode == "repeat":
        assert last[side][0]["state"] == "repeat_text"


@pytest.mark.parametrize("side", ["slice", "service"])
@pytest.mark.parametrize("mode", ["query", "namespace", "empty_select", "extra_key", "invalid"])
def test_only_equivalent_queries_are_tracked(side, mode):
    view = _check(_history(*_pages()[:2]) + _again(side=side, damaged=mode) + [_END])
    assert view["last"]["state"] == "one_side"
    assert view["last"][side] == [] and view["last"]["comparison"] is None


@pytest.mark.parametrize("first,second", [("slice", "service"), ("service", "slice")])
def test_latest_one_sided_repeat_supersedes_previous_pair_without_cross_turn_joins(first, second):
    history = _history(*_pages()[:2]) + _again(change="slice")
    next_attempt = _again(first, tag="one")
    other = _again(second, tag="two")
    snapshot = _check(history + next_attempt[:1])
    assert snapshot["pending"][first] == [5] and snapshot["last"]["comparison"]["state"] == "different"
    one = _check(history + next_attempt + other[:1])
    assert one["pending"][second] == [6] and one["last"]["state"] == "one_side"
    split = _check(history + next_attempt + other + [_END])["last"]
    assert split[first] == [] and split[second][0]["issued"] == 6
    assert split["state"] == "one_side" and split["comparison"] is None


@pytest.mark.parametrize("third", ["slice", "service", "other"])
def test_additional_calls_are_not_a_standalone_pair(third):
    last = _check(_history(*_pages()[:2]) + _again("service", "slice", third) + [_END])["last"]
    assert last["state"] == ("extra_calls" if third == "other" else "multiple")
    assert not last["comparison"]


@pytest.mark.parametrize("source", [None, True, 0, -2, 1.0, "1", 2, 3, 99])
def test_must_identify_the_initial_slice_read(source):
    assert not _check(_history(*_pages()[:2]) + _again() + [_END], source)


def test_unpaired_damaged_or_invalid_initial_comparison():
    original = _history(*_pages()[:2])
    assert not _check(original + [_END])
    assert not _check(original + _again("other") + [_END])
    assert not _check(original + _again(damaged="wrong_id") + [_END])
    first = _again(damaged="bad", tag="initial")
    assert not _check(first + _again() + [_END])


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("later", ["both", "slice", "service"])
def test_actor_preserves_the_first_comparison_and_shows_only_verified_new_pairs(wrapped, later):
    original = _history(*_pages(wrapped=wrapped)[:2], first=wrapped)
    prompt = _pending("shippingservice", wrapped, False)
    again = _again(*(() if later == "both" else (later,)), wrapped=wrapped, change="slice")
    messages = [*_logs(), prompt, *original[1:], *again, _END]
    actor, actions = _walk(messages, "fields")
    assert actions == [False, True, False, False] and actor.comparison["state"] == "matched"
    check = actor.latest["port_recheck"]["last"]
    assert check["turn"] == 3 and check["visible_from"] == 4
    if later == "both":
        assert check["comparison"]["state"] == "different"
    else:
        assert check["state"] == "one_side" and not check["comparison"]
    unmodified, _ = _walk(messages, None)
    assert "port_recheck" not in unmodified.latest
