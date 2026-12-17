"""An omitted wire key must stay omitted even when a projection can be fixed."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy

import pytest
from test_endpoint_dispatch import CORRECT, FIRST, SECOND
from test_endpoint_query import BAD_IP, query
from test_tool_localization_query import _raw

from scripts import selector_dispatch_audit as audit
from triage import (
    dispatch_draft,
    dispatch_review,
    endpoint_dispatch,
    endpoint_retry,
    query_outcome,
)

_KEYS = ("label_selector", "field_selector")
_OMIT = ((), _KEYS[:1], _KEYS[1:], _KEYS)


def _call(expr, omit=_KEYS, error=None):
    item = query(expr, err=error)
    for k in omit:
        del item["result"]["params"][k]
    return item


def _prefix(past=_KEYS, pending=_KEYS, *, peer=None):
    batch = [_call(SECOND, pending)]
    if peer:
        batch.append(peer)
    raw = _raw([_call(FIRST, past, BAD_IP)], batch)
    return raw["messages"][:5]


def _args(msg):
    return msg["tool_calls"][0]["function"]["arguments"]


def _indices(prefix):
    return {item["id"]: n for n, item in enumerate((q for m in prefix for q in m.get("tool_calls", [])), 1)}


@pytest.mark.parametrize("past", _OMIT)
@pytest.mark.parametrize("pending", _OMIT)
@pytest.mark.parametrize("static", [True, False])
def test_same_projection_with_exact_original_keys_and_no_later_answer(past, pending, static):
    prefix = _prefix(past, pending)
    baseline = deepcopy(prefix)
    preview = dispatch_draft.prepare(prefix, projections_only=True, static_checks=static)
    assert preview.state == "ready" and preview.positions == (1,)
    assert _args(preview.message) == _args(prefix[-1]).replace(".ip", "")
    assert not set(pending).intersection(json.loads(_args(preview.message)))
    _, choices, edits = endpoint_dispatch.freeze(prefix, _indices(prefix))
    assert choices[-1]["controls"] == [1] and choices[-1]["reason"] == "drop_ip"
    assert edits == {2: json.loads(_args(preview.message))}
    assert prefix == baseline


@pytest.mark.parametrize("omit", _OMIT[1:])
def test_first_occurrence_is_a_warning_only_even_with_a_later_error(omit):
    raw = _raw([_call(FIRST, omit, BAD_IP)])
    prefix = raw["messages"][:3]
    assert dispatch_review.plan(prefix).items == ()
    (item,) = dispatch_review.plan(prefix, static_checks=True).items
    assert item.params is None and item.summary["reason"] == "address_index"
    req = prefix[-1]["tool_calls"][0]
    reply = raw["messages"][3]
    saved = raw["tool_calls"][0]
    assert query_outcome.assess(req, reply, saved, issued=1, turn=1, reason="address_index") == "exact"
    saved["result"]["params"][omit[0]] = None
    with pytest.raises(ValueError):
        query_outcome.assess(req, reply, saved, issued=1, turn=1, reason="address_index")


@pytest.mark.parametrize(
    "damage",
    ["echo", "missing", "version", "namespace", "selector", "empty", "status", "name", "image", "alias", "id"],
)
def test_disputed_compact_reply_cannot_support_a_preview(damage):
    prefix = _prefix()
    reply = prefix[3]
    header, body = reply["content"].split('{"scope":', 1)
    data = json.loads('{"scope":' + body)
    if damage == "echo":
        header = header.replace('"kind":', '"label_selector": null, "kind":', 1)
    elif damage == "missing":
        del data["scope"]["label_selector"]
    elif damage == "version":
        data["scope"]["api_version"] = "v1"
    elif damage == "namespace":
        data["scope"]["namespace"] = "other"
    elif damage in ("empty", "selector"):
        data["scope"]["label_selector"] = "" if damage == "empty" else "x=y"
    elif damage == "image":
        reply["images"] = ["private"]
    elif damage == "alias":
        reply["params"] = {}
    elif damage == "id":
        header = header.replace(reply["tool_call_id"], "other", 1)
    else:
        reply[damage] = "other"
    reply["content"] = header + json.dumps(data)
    seen = endpoint_retry.scan(prefix, _indices(prefix))
    assert seen["observations"][0]["category"] == "unverified"
    assert not seen["decisions"][-1]["controls"]
    assert dispatch_draft.prepare(prefix, static_checks=True).message is None


@pytest.mark.parametrize("peer", _OMIT)
@pytest.mark.parametrize("same", [CORRECT, SECOND])
def test_compact_and_explicit_requests_cannot_collide(peer, same):
    prefix = _prefix(peer=_call(same, peer))
    assert all(p.expression is None for p in endpoint_dispatch.plan(prefix, _indices(prefix)))
    assert dispatch_draft.prepare(prefix, static_checks=True).message is None


@pytest.mark.parametrize(
    "patch",
    [
        {"namespace": None},
        {"namespace": "other"},
        {"kind": "services"},
        {"extra": None},
        {"label_selector": False},
        {"jq_expr": 0},
    ],
)
def test_never_guess_another_parameter(patch):
    prefix = _prefix()
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps(json.loads(fn["arguments"]) | patch)
    assert not dispatch_review.plan(prefix, static_checks=True).items


def test_literal_null_field_selector_has_priority_over_string_index():
    prefix = _prefix()
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps(json.loads(fn["arguments"]) | {"field_selector": "null"})
    (notice,) = dispatch_review.plan(prefix, static_checks=True).items
    assert notice.summary["reason"] == "literal_field_selector" and notice.params is None


def test_all_arms_only_receive_prefixes_and_emit_counts(monkeypatch, capsys):
    prefix = _prefix((), ())
    prefix[3]["content"] = _prefix()[3]["content"]
    before = deepcopy(prefix)
    modes = audit._modes()
    calls = []
    original = audit._decide

    def check(messages, static, counts):
        assert messages[-1]["role"] == "assistant" and messages[-1]["tool_calls"]
        calls.append(len(messages))
        return original(messages, static, counts)

    monkeypatch.setattr(audit, "_decide", check)
    counts = Counter()
    audit._run(iter(prefix), counts, modes)
    assert prefix == before and calls == [3] * 8 + [5] * 8
    assert counts == {"queries": 2, "compacted": 2}
    for mode, arms in modes.items():
        for arm, stats in arms.items():
            assert stats["batches"] == 2 and stats["projection_edits"] == 1
            assert stats["verify"] == int(mode == "static")
            if arm != "original":
                assert not stats["changed_drafts"] and not stats["changed_reviews"]
    monkeypatch.setattr(audit, "audit", lambda: modes)
    audit.main()
    text = capsys.readouterr().out
    assert json.loads(text) == modes
    assert all(
        s not in text for s in ("boutique", "addresses", "function", "jq_expr", "call_id", "Cannot index")
    )


def test_incomplete_batch_does_not_silently_shrink_the_comparison():
    prefix = _prefix()
    del prefix[3]
    with pytest.raises(ValueError, match="unverified issue-time comparison"):
        audit._run(prefix, Counter(), audit._modes())


def test_compact_reply_does_not_skip_the_requested_feedback_contract():
    prefix = _prefix()
    invalid = endpoint_retry.scan(prefix, _indices(prefix), replay_mode="unsupported")
    assert invalid["observations"][0]["category"] == "unverified"
    assert not invalid["decisions"][-1]["controls"]


@pytest.mark.parametrize("value", ["", "null", "app=frontend"])
def test_present_string_selector_is_never_treated_as_an_absent_filter(value):
    prefix = _prefix()
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps(json.loads(fn["arguments"]) | {"label_selector": value})
    assert endpoint_dispatch.plan(prefix, _indices(prefix))[0].reason == "different_scope"


def test_case_variant_keeps_its_original_wire_name():
    prefix = _prefix()
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = fn["arguments"].replace("endpointslices", "EndpointSlices")
    preview = dispatch_draft.prepare(prefix, projections_only=True, static_checks=True)
    assert preview.state == "ready"
    assert _args(preview.message) == fn["arguments"].replace(".ip", "")
