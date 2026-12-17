"""One unsigned field edit, then inspect only the history that actually followed."""

from copy import deepcopy

import pytest
from test_cart_slice_draft import _logs
from test_cart_stream import _ARGS, _plain
from test_decision_observer import _inspect, _tools
from test_deployment_fallback import _input
from test_dispatch_budget import _quote
from test_dispatch_response import _WIRE, _Model
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_query import BAD_IP, query
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts.cart_slice_dispatch import _batch
from triage import decision_correction as gate


def _feed(actor, history, row):
    wire = {k: v for k, v in row.items() if k != "token_count"}
    msg = _plain(wire) if wire.get("tool_calls") else _Model(**{**wire, "tool_calls": None})
    before = msg.model_dump()
    _inspect(actor, msg)
    chosen = actor.choose(history, msg, compacted=False, tools=_tools())
    assert msg.model_dump() == before
    return chosen is not msg, chosen.model_dump(**_WIRE)


def _walk(messages, policy):
    first = next(i for i, m in enumerate(messages) if m["role"] == "assistant")
    prefix = messages[:first]
    actor = gate.FieldCorrection(prefix, policy=policy, **_ARGS)
    actions = []
    for m in messages[first:]:
        if m["role"] != "assistant":
            prefix.append(m)
            continue
        changed, result = _feed(actor, prefix, m)
        actions.append(changed)
        prefix.append({**result, "token_count": 123})
    return actor, actions


@pytest.mark.parametrize("policy", [None, "all", "observe", True, [], "caller", "fields"])
def test_generic_fix_requires_deliberate_opt_in(policy):
    history = _raw([_bad()], [query(SECOND)])["messages"][:-2]
    original = deepcopy(history)
    actor, steps = _walk(history, policy)
    assert steps == [False, policy == "fields"]
    assert actor.observed == 2 and actor.active and original == history
    if policy == "fields":
        assert actor.adopted == {
            "position": 1,
            "issued": 2,
            "turn": 2,
            "kind": "address_field",
            "receipt": "awaiting",
        }
    else:
        assert actor.adopted is None


@pytest.mark.parametrize("policy", ["caller", "fields", None, "all"])
@pytest.mark.parametrize("wrapped", [True, False])
def test_caller_backed_port_correction_mapping(policy, wrapped):
    pending = _batch("shippingservice", wrapped, False)
    actor, steps = _walk([*_logs(), pending], policy)
    assert steps == [False, policy in ("caller", "fields")]
    if steps[-1]:
        assert actor.adopted["position"] == (1 if wrapped else 2)
        assert actor.adopted["kind"] == "caller_ports"
        assert actor.adopted["issued"] == (2 if wrapped else 3)
    else:
        assert actor.adopted is None


@pytest.mark.parametrize(
    "expr, rows, error, expected",
    [
        (CORRECT, [], None, "empty"),
        (CORRECT, [{"peers": ["private"]}], None, "nonempty"),
        (CORRECT, [], BAD_IP, "diagnostic"),
        (SECOND, [{"peers": ["private"]}], None, "unverified"),
    ],
)
def test_receipt_describes_the_new_query_not_the_fault(expr, rows, error, expected):
    before = _raw([_bad()], [query(SECOND)])["messages"]
    after = _raw([_bad()], [query(expr, rows, err=error)])["messages"]
    actor, steps = _walk([*before[:-2], *after[-2:]], "fields")
    assert actor.observed == 3 and not actor.active
    assert steps == [False, True, False] and actor.adopted["receipt"] == expected
    assert actor.latest["state"] == "answer"
    assert "private" not in repr(vars(actor))


def test_an_adopted_call_cannot_accept_the_unmodified_historical_continuation():
    original = _raw([_bad()], [query(SECOND)])["messages"]
    actor, _ = _walk(original[:-2], "fields")
    changed, _ = _feed(actor, original[:-1], original[-1])
    assert not changed and not actor.active and actor.latest is None
    assert actor.adopted["receipt"] == "awaiting" and actor.observed == 2


@pytest.mark.parametrize("mode", ["quote", "deployment", "sibling", "multiple", "table"])
def test_isolation_and_budget(mode):
    choices = {
        "quote": _quote(),
        "deployment": [_input()],
        "sibling": _raw([_service()], [result(params=CONFLICT), _reduced()])["messages"][:-3],
        "multiple": _raw([_bad(), _service()], [query(SECOND), _reduced()])["messages"][:-3],
        "table": _raw([_service()], [_reduced()])["messages"][:-2],
    }
    actor, steps = _walk(choices[mode], "fields")
    assert actor.latest and actor.active
    if mode == "multiple":
        assert actor.latest["candidate"]["state"] == "multiple"
    if mode == "table":
        assert steps == [False, True] and actor.adopted["kind"] == "table_fields"
    else:
        assert not any(steps) and actor.adopted is None


def test_receipt_after_application_does_not_grant_another_change():
    original = _raw([_bad()], [query(SECOND)], [_service()], [_reduced()])["messages"]
    corrected = _raw([_bad()], [query(CORRECT)], [_service()], [_reduced()])["messages"]
    reply = next(
        i
        for i, msg in enumerate(original)
        if msg.get("role") == "tool" and msg["content"] != corrected[i]["content"]
    )
    actor, steps = _walk([*original[:reply], *corrected[reply:]], "fields")
    assert steps == [False, True, False, False, False] and actor.observed == 5
    assert actor.adopted["kind"] == "address_field" and actor.adopted["receipt"] == "empty"


@pytest.mark.parametrize("case", ["signature", "serializer", "approval", "tamper"])
def test_no_fallback_adoption_or_credit_on_gate_failure(monkeypatch, case):
    original = _raw([_bad()], [query(SECOND)])["messages"][:-2]
    if case == "approval":
        original[-2]["pending_approval"] = False
    elif case == "signature":
        original[-1]["thought_signature"] = "private"
    elif case == "serializer":

        def fail(*args, **kwargs):
            raise ValueError("private")

        monkeypatch.setattr(gate.dispatch_response, "prepare", fail)
    else:
        prepare = gate.dispatch_response.prepare

        def tampered(*args, **kwargs):
            draft = prepare(*args, **kwargs)
            draft.message.tool_calls[0].function.signature = "private"
            return draft

        monkeypatch.setattr(gate.dispatch_response, "prepare", tampered)
    actor, actions = _walk(original, "fields")
    assert not any(actions) and actor.adopted is None
    assert "private" not in repr(vars(actor))
