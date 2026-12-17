"""Approval state, matching records and independent controls for the synthetic loop."""

from collections import Counter
from copy import deepcopy
from types import SimpleNamespace as Box

import pytest

from scripts import cart_stream_resume as task
from triage import service_decision


def test_independent_order_and_response_layout_controls(monkeypatch):
    rows = []
    totals = {}

    def exercise(programs, session, logs, lines, mode, wrapped, reverse, arm, *, split, swap, resume):
        requests = task.loop.study._batch(session.name, wrapped, False)["tool_calls"]
        first = requests[-1 if swap else 0]["id"]
        rows.append((split, first, reverse, wrapped, arm, mode))
        if arm == "approval":
            resume(None, [])
        else:
            assert resume is None
        return Counter(cases=1)

    def fork(program, models, session, mode, group, *_):
        for action in task._ACTIONS:
            group[action].update(cases=1)

    monkeypatch.setattr(task, "_fork", fork)
    monkeypatch.setattr(task.loop, "_exercise", exercise)
    task.compare({True: object()}, Box(name="shippingservice"), None, None, None, totals)
    assert len(rows) == len(set(rows)) == 64
    for name, group in task.summarize(totals).items():
        assert group["target"]["cases"] == 8 and group["allow"]["cases"] == 8
        assert (
            sum((name.startswith("split") == split and f"_{first}_first" in name) for split, first, *_ in rows)
            == 16
        )


@pytest.mark.parametrize("change", ["omit", "rename", "empty", "different", "all_missing", "unequal"])
def test_incomparable_layouts_are_rejected(change):
    rows = {
        label: {k: Counter(cases=1) for k in (*task._ACTIONS, "target", "pause")}
        for label, _, _ in task._layouts()
    }
    key = next(iter(rows))
    if change == "omit":
        del rows[key]
    if change == "rename":
        rows["other"] = rows.pop(key)
    if change == "empty":
        rows.clear()
    if change == "different":
        rows[key]["allow"]["confirmed"] = 1
    if change in ("all_missing", "unequal"):
        for group in rows.values():
            if change == "all_missing":
                del group["abandon"]
            else:
                group["pause"]["cases"] = 2
    with pytest.raises(ValueError):
        task.summarize(rows)


def _refusal(action):
    content = "Tool execution was denied by the user." if action == "deny" else "Tool execution was cancelled"
    record = {
        "tool_name": task.loop._JQ,
        "tool_call_id": "slice",
        "result": {"status": "error", "error": content},
    }
    reply = {"role": "tool", "tool_call_id": "slice", "name": task.loop._JQ, "content": content}
    pending = [{"role": "assistant"}, {"role": "tool"}, {"pending": True}, {"tool_call_id": "service"}]
    expected = task.loop.study._batch("shippingservice", False, True, target="shippingservice")
    messages = deepcopy([*pending[:2], expected, reply, pending[3]])
    if action == "abandon":
        messages.append({"role": "user", "content": "next"})
    messages.append({"role": "assistant", "content": "done"})
    end = {"messages": messages, "tool_calls": [deepcopy(record)], "num_llm_calls": 3, "content": "done"}
    events = [Box(event="result", data=record), Box(event="count"), Box(event="end", data=end)]
    state = {"need": "slice", "evidence": {"slice": []}, "target_ready": None, "slice_basis": None}
    return events, pending, expected, state


@pytest.mark.parametrize("action", ["deny", "abandon"])
@pytest.mark.parametrize(
    "damage",
    ["correct", "reason", "service", "evidence", "basis", "match", "receipt", "history", "name", "reply"],
)
def test_denied_and_abandoned_reads_remain_unknown(monkeypatch, action, damage):
    events, pending, expected, state = _refusal(action)
    end = events[-1].data
    messages = end["messages"]
    monkeypatch.setattr(service_decision, "preview", lambda *a, **kw: Box(summary=state))
    if damage == "correct":
        counts = task._result(events, pending, expected, "shippingservice", "aligned", action)
        assert counts == Counter(cases=1, held=1, confirmed=0)
        return
    if damage == "reason":
        events[0].data["result"]["error"] = "different"
        end["tool_calls"][0]["result"]["error"] = "different"
        messages[3]["content"] = "different"
    if damage == "service":
        messages[4]["tool_call_id"] = "old"
    if damage == "evidence":
        state["evidence"]["slice"].append({})
    if damage == "basis":
        state["slice_basis"] = 2
    if damage == "match":
        state["target_ready"] = 1
    if damage == "receipt":
        end["tool_calls"][0]["tool_call_id"] = "service"
    if damage == "history":
        messages[2]["tool_calls"][1]["function"]["arguments"] = "{}"
    if damage == "name":
        messages[3]["name"] = "other"
    if damage == "reply":
        messages[3]["content"] = ""
    with pytest.raises(ValueError):
        task._result(events, pending, expected, "shippingservice", "aligned", action)
