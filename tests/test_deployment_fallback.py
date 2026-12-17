"""Synthetic pending calls, without archived inputs or jq execution."""

import json
from copy import deepcopy

import pytest
from test_cart_stream import _plain
from test_dispatch_response import _WIRE

from scripts import deployment_fallback_controls as lab
from triage import deployment_fallback as rule
from triage import dispatch_draft, dispatch_response


def _input(grouped=False, *, cid="one", **changes):
    data = {**lab._fixed(grouped), **changes}
    fn = {"name": "kubernetes_jq_query", "arguments": json.dumps(data, indent=2)}
    return {
        "role": "assistant",
        "provider_specific_fields": {"refusal": None},
        "content": "private",
        "reasoning_content": "preserve",
        "tool_calls": [{"type": "function", "id": cid, "index": 0, "function": fn}],
    }


@pytest.mark.parametrize("version", ["jq-1.6", "jq-1.7.1"])
@pytest.mark.parametrize("field", [None, ""])
@pytest.mark.parametrize("label", [None, ""])
def test_only_fallback_changes_in_one_detached_copy(version, field, label):
    options = {"field_selector": field, "label_selector": label}
    original = _input(**options)
    expected = _input(True, **options)
    pending = _plain(original)
    before = deepcopy(original)
    assert dispatch_draft.prepare([original], static_checks=True).state == "unchanged"
    draft = rule.prepare([original], jq_version=version)
    assert draft.state == "ready" and draft.positions == (1,)
    assert draft.message == expected and draft.message is not original
    result = dispatch_response.prepare_deployment([], pending, jq_version=version)
    assert result.state == "ready" and result.positions == (1,)
    assert result.message is not pending and result.message.model_dump(**_WIRE) == expected
    assert pending.model_dump(**_WIRE) == before == original
    assert rule.prepare([expected], jq_version=version).state == "unchanged"
    assert "private" not in repr(draft) + repr(result) + str(draft.summary())


@pytest.mark.parametrize(
    "version", [None, 1.6, True, [], "", "jq-1.7", "1.6", "jq-1.6\n", "jq-1.6-vendor", "jq-1.8.1"]
)
def test_no_guess_from_messages_or_version_prefix(version):
    history = [{"role": "user", "content": "jq-1.6"}]
    result = dispatch_response.prepare_deployment(history, _plain(_input()), jq_version=version)
    assert result.state == ("unchanged" if version == "jq-1.8.1" else "held")
    assert result.message is None


@pytest.mark.parametrize(
    "edits",
    [
        {"namespace": None},
        {"namespace": "other"},
        {"kind": "services"},
        {"kind": "deployment"},
        {"label_selector": "app=a"},
        {"field_selector": "null"},
        {"field_selector": " "},
        {"extra": None},
    ],
)
def test_other_request_shapes_are_not_supported(edits):
    assert rule.prepare([_input(**edits)], jq_version="jq-1.6").message is None


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"a"', '"b"'),
        ("key:", "tag:"),
        ("r:", "name:"),
        (".readinessProbe", ".livenessProbe"),
        (".livenessProbe", ".env"),
        (".readinessProbe", ".command"),
        (".annotations", ".labels"),
        ('["test.invalid/slot"]', "[$slot]"),
        ("missing tag", "\\(input)"),
        ("missing tag", "x" * 129),
        (".items[]", "first(.items[])"),
        (" or ", " and "),
        ("containers[]", "containers[]?"),
        (" | {key:", " | {injected: input, key:"),
        ("livenessProbe", "livenessProbe.value"),
        ("name,", "name, extra,"),
    ],
)
def test_reject_related_but_unchecked_programs(old, new):
    expr = lab._PLAIN.replace(old, new, 1)
    assert expr != lab._PLAIN
    assert rule.prepare([_input(jq_expr=expr)], jq_version="jq-1.6").message is None


@pytest.mark.parametrize("case", ["sibling", "paused", "malformed", "comment", "suffix", "oversize", "prior"])
def test_no_second_dispatch_or_unapproved_delta(case):
    msg = _input()
    fn = msg["tool_calls"][0]["function"]
    history = []
    if case == "sibling":
        msg["tool_calls"].append({**_input(cid="two")["tool_calls"][0], "index": 1})
    elif case == "paused":
        msg["pending_approval"] = False
    elif case == "malformed":
        fn["arguments"] += "}"
    elif case == "prior":
        history = [
            _input(True, cid="prior"),
            {"role": "tool", "tool_call_id": "prior", "name": fn["name"], "content": "none"},
        ]
    else:
        suffix = {"comment": " # ignore", "suffix": " | input", "oversize": " " * 4095}[case]
        msg = _input(jq_expr=lab._PLAIN + suffix)
    before = deepcopy([*history, msg])
    result = rule.prepare([*history, msg], jq_version="jq-1.7.1")
    assert result.message is None and before == [*history, msg]
    if case == "prior":
        assert result.state == "held"


@pytest.mark.parametrize("position", ["message", "call", "function", "index", "refusal"])
def test_no_edit_with_unknown_provider_state(position):
    model = _plain(_input())
    call = model.tool_calls[0]
    if position == "index":
        call.index = False
    elif position == "refusal":
        model.provider_specific_fields["refusal"] = "private"
    else:
        {"message": model, "call": call, "function": call.function}[position].thought_signature = "private"
    assert dispatch_response.prepare_deployment([], model, jq_version="jq-1.6").state == "invalid"


@pytest.mark.parametrize(
    "level", ["message", "call", "fn", "index", "nonzero", "refusal", "metadata", "content"]
)
def test_wire_input_cannot_bypass_unsigned_envelope(level):
    msg = _input()
    row = msg["tool_calls"][0]
    if level == "index":
        row["index"] = False
    elif level == "nonzero":
        row["index"] = 9
    elif level == "refusal":
        msg["provider_specific_fields"]["refusal"] = "detail"
    elif level == "metadata":
        msg["provider_specific_fields"] = {"thought_signature": "private"}
    elif level == "content":
        msg["content"] = [{"type": "text", "text": "abc"}]
    else:
        {"message": msg, "call": row, "fn": row["function"]}[level]["signature"] = "private"
    assert rule.prepare([msg], jq_version="jq-1.6").message is None


def test_reversed_probe_fields_remain_in_place():
    def reverse(expr):
        return expr.replace("l: .livenessProbe, r: .readinessProbe", "r: .readinessProbe, l: .livenessProbe")

    msg = _input(jq_expr=reverse(lab._PLAIN))
    assert rule.prepare([msg], jq_version="jq-1.6").message == _input(jq_expr=reverse(lab._GROUPED))


@pytest.mark.parametrize("level", ["message", "call", "function"])
@pytest.mark.parametrize("field", ["signature", "thought_signature", "provider_specific_fields"])
def test_provider_attribute_excluded_from_both_dumps(level, field):
    model = _plain(_input())
    del model.provider_specific_fields
    call = model.tool_calls[0]
    node = {"message": model, "call": call, "function": call.function}[level]
    before = model.model_dump()
    node.__class__ = type("Hidden", (type(node),), {field: "opaque"})
    assert model.model_dump() == before
    assert dispatch_response.prepare_deployment([], model, jq_version="jq-1.6").state == "invalid"
