"""Local only. No inputs from a trace, model or cluster. Outputs contain only test names and states."""

from __future__ import annotations

import json
import sys
from copy import deepcopy

from pydantic import BaseModel, ConfigDict, Field, SerializeAsAny, field_serializer

from scripts.dispatch_order_controls import _fixture
from triage import dispatch_draft, dispatch_response, holmes_io

OPTS = {"exclude_defaults": True, "exclude_unset": True, "exclude_none": True}


class Fn(BaseModel):
    name: str
    arguments: str


class Call(BaseModel):
    id: str
    type: str
    function: SerializeAsAny[Fn]


class Message(BaseModel):
    role: str
    tool_calls: list[SerializeAsAny[Call]]


class HiddenPause(Call):
    pending_approval: bool = Field(exclude=True)


class HiddenToken(Call):
    approval_token: str = Field(exclude=True)


class Alias(Fn):
    model_config = ConfigDict(extra="allow")
    arguments: str = Field(alias="payload")


class WrongID(Call):
    @field_serializer("id")
    def presented(self, value: str):
        return value.removeprefix("wrong-")


class WrongName(Fn):
    @field_serializer("name")
    def presented(self, value: str):
        return value.removeprefix("wrong-")


def wire(msg):
    return msg.model_dump(**OPTS)


def check(ok):
    if not ok:
        raise AssertionError("control mismatch")


def replace(base, first):
    return Message(role=base.role, tool_calls=[first, base.tool_calls[1]])


def stale(base):
    snapshot = deepcopy(wire(base))

    class Captured(Message):
        def model_dump(self, **kwargs):
            return deepcopy(snapshot)

    return Captured(**snapshot)


def make(case):
    raw = _fixture("table", "different_broken")
    base = Message(**raw)
    first = base.tool_calls[0]
    call = raw["tool_calls"][0]
    fn = call["function"]
    check(holmes_io._same_json(wire(base), raw))
    expected = (1, 2)
    if case == "plain":
        obj = base
    elif case == "hidden_pause":
        obj = replace(base, HiddenPause(**call, pending_approval=True))
        check(obj.tool_calls[0].pending_approval is True)
        check("pending_approval" not in obj.tool_calls[0].model_dump())
    elif case == "hidden_token":
        obj = replace(base, HiddenToken(**call, approval_token="synthetic-marker"))
        check(obj.tool_calls[0].approval_token == "synthetic-marker")
        check("approval_token" not in obj.tool_calls[0].model_dump())
    elif case == "alias_shadow":
        alt = Alias(**fn, payload="{}")
        check(alt.arguments != fn["arguments"] and alt.model_dump()["arguments"] == fn["arguments"])
        obj = replace(base, Call(**{**call, "function": alt}))
        check(obj.tool_calls[0].function.arguments != wire(obj)["tool_calls"][0]["function"]["arguments"])
    elif case == "stale_dump":
        obj = stale(base)
        probe = obj.model_copy(deep=True)
        probe.tool_calls[0].function.arguments = "{}"
        check(wire(probe)["tool_calls"][0]["function"]["arguments"] != probe.tool_calls[0].function.arguments)
        check(holmes_io._same_json(wire(probe), wire(base)))
    elif case in ("shared_function", "distinct_function"):
        # Two collisions leave the middle request independently editable. A test
        # with only two identical requests would already have no viable edit.
        extra = Call(id="third", type="function", function=first.function)
        if case == "distinct_function":
            extra = extra.model_copy(deep=True)
        obj = Message(role=base.role, tool_calls=[*base.tool_calls, extra])
        raw["tool_calls"].append({**deepcopy(call), "id": "third"})
        for probe in [obj, obj.model_copy(deep=True)]:
            shared = probe.tool_calls[0].function is probe.tool_calls[2].function
            check(shared == (case == "shared_function"))
        expected = (2,)
    elif case == "id_dump":
        obj = replace(base, WrongID(**{**call, "id": "wrong-" + first.id}))
        check(obj.tool_calls[0].id != wire(obj)["tool_calls"][0]["id"])
    elif case == "name_dump":
        alt = WrongName(**{**fn, "name": "wrong-" + fn["name"]})
        obj = replace(base, Call(**{**call, "function": alt}))
        check(obj.tool_calls[0].function.name != wire(obj)["tool_calls"][0]["function"]["name"])
    else:
        raise AssertionError("case")
    check(holmes_io._same_json(wire(obj), raw))
    ready = dispatch_draft.prepare([raw], projections_only=False)
    check(ready.state == "ready" and ready.positions == expected)
    return obj, ready


def signature(obj):
    return (
        deepcopy(wire(obj)),
        deepcopy(obj.model_dump()),
        tuple(
            (
                t.id,
                t.type,
                t.function.name,
                t.function.arguments,
                getattr(t, "approval_token", None),
                getattr(t, "pending_approval", None),
            )
            for t in obj.tool_calls
        ),
    )


CASES = (
    "plain",
    "hidden_pause",
    "hidden_token",
    "alias_shadow",
    "stale_dump",
    "shared_function",
    "distinct_function",
    "id_dump",
    "name_dump",
)


def run(case):
    obj, ready = make(case)
    snapshot = signature(obj)
    history = []
    result = dispatch_response.prepare(history, obj, projections_only=False)
    check(not history and signature(obj) == snapshot)
    if case in ("plain", "distinct_function"):
        check(result.state == "ready" and result.positions == ready.positions)
        copy = result.message
        check(type(copy) is type(obj) and copy is not obj and copy.tool_calls is not obj.tool_calls)
        check(holmes_io._same_json(wire(copy), ready.message))
        for old, worker, row in zip(obj.tool_calls, copy.tool_calls, ready.message["tool_calls"], strict=True):
            check(old is not worker and old.function is not worker.function)
            check(worker.id == row["id"] and worker.type == row["type"])
            check(worker.function.name == row["function"]["name"])
            check(worker.function.arguments == row["function"]["arguments"])
        copy.tool_calls[0].function.arguments = "changed"
        check(signature(obj) == snapshot)
    else:
        check(result.state in ("invalid", "held") and result.message is None and not result.positions)
    return result.state


def main():
    if sys.argv[1:]:
        return 2
    try:
        results = {case: run(case) for case in CASES}
    except Exception:  # noqa: BLE001 - model exceptions can expose raw input
        print("Cannot verify synthetic model copies.", file=sys.stderr)
        return 2
    print(json.dumps(results, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
