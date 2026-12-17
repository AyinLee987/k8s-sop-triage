"""The slice-level preview is conditional, private and never means a read succeeded."""

import json
from copy import deepcopy
from itertools import permutations

import pytest
from test_endpoint_query import BAD_IP, IP, ITERATE, query
from test_query_arguments_history import _history
from test_tool_coach_query import _prefix

from scripts import endpoint_refresh_controls as pair
from triage import (
    endpoint_evidence,
    endpoint_progress,
    endpoint_query,
    endpoint_slice_preview,
    tool_coach,
)

_GUARD = "if (.ports == null) then (null) else " + pair._PORTS + " end"
_EXPECTED = pair._FLAT.replace(pair._PORTS, _GUARD)


def _error(expr=pair._FAILED):
    return query(expr, err=ITERATE)


def _read(messages):
    before = deepcopy(messages)
    views = endpoint_slice_preview.at_decision(messages)
    assert messages == before
    public = repr(views) + json.dumps([v.summary for v in views])
    for text in (
        "demo-cart",
        "private",
        "metadata",
        "jq_expr",
        "tool_call_id",
        "boutique",
        "Cannot iterate",
        "grpc",
        ".items",
        "sliceName",
    ):
        assert text not in public
    for v in views:
        assert (v.params is not None) == (v.summary["decision"] == "preview")
    return views


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("order", list(permutations(("source", "name", "ready"))))
@pytest.mark.parametrize("port", [".port", "{d:.port,n:.name,a:.appProtocol,u:.protocol}", "{name,protocol}"])
def test_every_position_and_alias_keeps_literals_and_other_members(wrapped, existing, order, port):
    # Delimiters and a fake constructor inside the label must not move.
    prefix = '.items[]|select(.metadata.labels["private,{q:.ports}"]=="a} b")|{tag:.metadata.labels["other,p"],'
    if existing:
        prefix += "owner:.metadata.name,"
    fields = {
        "source": "slots : [ .ports[] | " + port + " ]",
        "name": "name:.targetRef.name",
        "ready": "ok:.conditions.ready",
    }
    expr = (
        prefix + "m:[.endpoints[]? | { " + ", ".join(fields[k] for k in order) + " }],ns:.metadata.namespace}"
    )
    if wrapped:
        expr = "[" + expr + "]"
    failed = _error(expr)
    result = failed["result"]
    body = json.loads(result["data"])
    for k, v in (("field_selector", "metadata.name!=skip"), ("label_selector", "tier=private")):
        body["scope"][k] = result["params"][k] = v
    result["data"] = json.dumps(body)
    messages = _prefix([failed])
    (item,) = _read(messages)
    assert item.summary["added_name"] is not existing
    revised = item.params["jq_expr"]
    assert revised.startswith(("[" if wrapped else "") + prefix)
    assert revised.count(fields["name"]) == revised.count(fields["ready"]) == 1
    assert revised.count("[ .ports[] | " + port + " ]") == 1 and "then (null) else" in revised
    assert item.params == dict(result["params"], jq_expr=revised)
    shape = endpoint_query._projection(revised)
    assert shape.wrapped == wrapped and shape.slice_access == "guarded"
    assert shape.slice_key == "slots" and shape.fields["owner" if existing else "sliceName"] == ".metadata.name"
    assert shape.endpoint_fields == {"name": ".targetRef.name", "ok": ".conditions.ready"}


def test_preview_matches_fixed_layout_and_existing_coach_keeps_original_edit():
    messages = _prefix([_error()])
    (item,) = _read(messages)
    assert item.params["jq_expr"] == _EXPECTED
    assert item.summary == {
        "issued": 1,
        "turn": 1,
        "visible_from": 2,
        "decision": "preview",
        "added_name": False,
        "first_check": "review_preview",
    }
    assert tool_coach.advise(messages)[0].params["jq_expr"] == pair._REPAIRED


@pytest.mark.parametrize(
    "expr",
    [
        pair._FAILED.replace(".endpoints[]?", ".endpoints[]"),
        pair._FAILED.replace("a:.addresses", "a:[.addresses[]]"),
        pair._FAILED.replace("s:.metadata.name", "p:.metadata.name"),
        pair._FAILED.replace("s:.metadata.name", "sliceName:.metadata.namespace"),
        pair._FAILED.replace("s:.metadata.name", "top:.ports"),
        pair._FAILED.replace("a:.addresses,r:.conditions.ready,", ""),
        pair._FAILED.replace("a:.addresses", "Ready:.addresses"),
        pair._FAILED.replace("{name,protocol,port}", "{Ready:.name,protocol,port}"),
        pair._FAILED.replace("{name,protocol,port}", r'"\(.port)"'),
    ],
)
def test_hold_layout_if_the_edit_is_not_a_lossless_single_move(expr):
    (view,) = _read(_prefix([_error(expr)]))
    assert view.summary["decision"] == "layout"


@pytest.mark.parametrize("prior", [_EXPECTED, pair._FLAT])
@pytest.mark.parametrize("spaces", [False, True])
@pytest.mark.parametrize("together", [True, False])
def test_guarded_and_ordinary_forms_collide_even_before_reply_is_interpreted(prior, spaces, together):
    if spaces:
        prior = prior.replace(" | ", "|")
    old = query(prior)
    turns = ([old, _error()],) if together else ([old], [_error()])
    (first,) = _read(_prefix(*turns))
    assert first.summary["decision"] == "already_issued"
    (newer,) = _read(_prefix([query(prior.replace("demo-cart", "different"))], [_error()]))
    assert newer.params["jq_expr"] == _EXPECTED


def test_parallel_collision_pending_call_and_repeated_original_draft():
    shared = _read(_prefix([_error(), _error()]))
    assert [v.summary["decision"] for v in shared] == ["shared", "shared"]
    pending = _prefix([query(pair._OLD["raw"])], [_error()])
    pending.pop(3)
    (held,) = _read(pending)
    assert held.summary["decision"] == "incomplete_batch"
    (exact,) = _read(_prefix([query(pair._REPAIRED)], [_error()]))
    assert exact.summary["decision"] == "review_original"


def test_exclude_only_verified_malformed_arguments_for_a_different_kind():
    messages = _history(["jq"], [_error()])["messages"][:-1]
    (valid,) = _read(messages)
    assert valid.params["jq_expr"] == _EXPECTED
    (incomplete,) = _read(messages[:3] + messages[4:])
    assert incomplete.params is None
    messages[3]["status"] = "error"
    (held,) = _read(messages)
    assert held.params is None


def test_no_later_page_or_unverified_source_can_manufacture_a_preview():
    assert not _read(_prefix([query(IP, err=BAD_IP)]))
    assert not _read(_prefix([_error()], [query(_EXPECTED)]))
    messages = _prefix([_error()])
    assert not _read(messages[:-1])
    assert not _read(messages + [messages[-1]])
    messages[-1]["content"] = messages[-1]["content"].replace("demo-cart", "other", 1)
    assert not _read(messages)


@pytest.mark.parametrize("value", [None, [], [{"name": "grpc", "port": 7070, "protocol": "TCP"}]])
def test_followup_distinguishes_observed_members_and_observed_port_fields(value):
    data = [{"s": "demo-0", "e": [{"a": ["192.0.2.1"], "r": True}], "p": value}]
    reply = query(_EXPECTED, data)
    pages = endpoint_progress.at_decision(_prefix([_error()], [reply]))
    assert pages[0]["coverage"] == ("single_page" if value else "partial")
    result = reply["result"]
    summary = endpoint_evidence.summarize(result["params"], json.loads(result["data"]), target=pair._TARGET)
    assert summary["target_ready"] == int(bool(value))
    assert summary["target_unresolved"] == int(not value)


@pytest.mark.parametrize(
    "bad",
    [
        _GUARD.replace("==", "!="),
        _GUARD.replace("then (null)", "then []"),
        _GUARD.replace(".ports[]", ".ports[]?"),
        _GUARD.replace("(.ports", "(.addresses"),
        _GUARD.replace(" end", ""),
        _GUARD.replace("null", "false"),
        _GUARD.replace(pair._PORTS, ".ports"),
        _GUARD.replace(pair._PORTS, "[.ports[] | .secret]"),
    ],
)
def test_only_the_closed_parent_guard_is_parsed(bad):
    with pytest.raises(ValueError):
        endpoint_query._projection(pair._FLAT.replace(pair._PORTS, bad))
    with pytest.raises(ValueError):
        endpoint_query._projection(pair._FAILED.replace(pair._PORTS, _GUARD))
