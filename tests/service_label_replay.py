"""Measure program-verifiable responses on the original synthetic query choices."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_action_reader as actions

from triage import service_decision, service_label_draft

_require = actions._require
_NEED = {
    "M": "matched",
    "D": "review_difference",
    "P": "review_partial",
    "X": "conflict",
    "R": "review_members",
}
_DAMAGE = (
    "wrong_service",
    "no_label",
    "row_loss",
    "scope",
    "status",
    "count",
    "truncated",
    "error_with_rows",
    "stale_echo",
)


def _choices():
    path = Path(__file__).parent / "fixtures" / "service_action_answers.json"
    return json.loads(path.read_bytes())["choices"]


def _pending(case, choice, reverse=False):
    _, name, _, _, _ = case
    _, _, prefix, slices = actions._page(*case)
    if reverse:
        prefix[1:] = reversed(prefix[1:])
    pending = actions.lab._inputs(name, False)[1]
    actions._expr(pending, 0, choice)
    return [*prefix, pending], slices


def _history(messages, slices):
    """Generate a separate full echo and result for each projection, never modify an old observation."""
    req = messages[-1]["tool_calls"][0]
    args = json.loads(req["function"]["arguments"])
    status, rows = actions._project(args["jq_expr"], slices)
    _require(status == "complete")
    data = {
        "scope": {
            **{k: args.get(k) for k in ("namespace", "field_selector", "label_selector")},
            "resource": args["kind"],
            "api_version": "discovery.k8s.io/v1",
        },
        "matches_found": len(rows),
        "total_items_processed": len(slices),
        "results": rows,
        "stderr": None,
        "notes": [],
    }
    from triage import tool_evidence

    fn = req["function"]
    meta = {"tool_name": fn["name"], "tool_call_id": req["id"]}
    echo = tool_evidence._ECHO + fn["arguments"] + tool_evidence._END
    reply = {
        "role": "tool",
        "name": fn["name"],
        "tool_call_id": req["id"],
        "content": echo + tool_evidence._META + json.dumps(meta) + json.dumps(data),
    }
    return [*messages, reply], rows


def _damage(history, old, damage):
    copy = deepcopy(history)
    reply = copy[-1]
    if damage in ("no_label", "row_loss", "stale_echo"):
        prefix, sep, body = reply["content"].partition('{"scope":')
        data = json.loads(sep + body)
        if damage == "no_label":
            del data["results"][-1]["svc"]
        elif damage == "row_loss":
            data["results"].pop()
            data["matches_found"] -= 1
        else:
            prefix = old[-1]["content"].partition('{"scope":')[0]
        reply["content"] = prefix + json.dumps(data)
    else:
        actions.task.receipts._alter(copy, damage)
    return copy


def _compare(messages, name, slices, mode):
    before = deepcopy(messages)
    draft = service_label_draft.prepare(messages)
    _require(draft.state == "ready" and draft.positions == (1,) and messages == before)
    old, left = _history(messages, slices)
    new, right = _history([*messages[:-1], draft.message], slices)
    _require(left == [{k: v for k, v in row.items() if k != "svc"} for row in right])
    _require(all(row["svc"] == name for row in right))
    a = service_decision.preview(old, name, budget=1)
    b = service_decision.preview(new, name, budget=1)
    _require(a.summary["need"] == "slice" and not a.summary["evidence"]["slice"] and len(a.queries) == 1)
    _require(b.summary["evidence"]["slice"] == [{"issued": 3, "turn": 2, "visible_from": 3}] and not b.queries)
    _require(b.summary["need"] == _NEED[actions.task._MODES[mode]])
    result = Counter(
        pairs=1,
        proposed_extra_before=len(a.queries),
        proposed_extra_after=len(b.queries),
        checked_before=len(a.summary["evidence"]["slice"]),
        checked_after=len(b.summary["evidence"]["slice"]),
        input_bytes_added=len(actions._expr(draft.message, 0).encode())
        - len(actions._expr(messages[-1], 0).encode()),
        row_bytes_added=len(actions._dump(right).encode()) - len(actions._dump(left).encode()),
    )
    result[b.summary["need"]] += 1
    for damage in _DAMAGE:
        plan = service_decision.preview(_damage(new, old, damage), name, budget=1)
        _require(plan and plan.summary["need"] == "slice" and not plan.summary["evidence"]["slice"])
        result["held"] += 1
    return result


def collect():
    totals = {}
    for book, choices in _choices().items():
        count = totals[book] = Counter()
        for case in actions._order():
            code, name, _, mode, _ = case
            choice = choices[code]
            if choice == "stop":
                count["stopped"] += 1
                continue
            orders = []
            for reverse in (False, True):
                pending, slices = _pending(case, choice, reverse)
                orders.append(_compare(pending, name, slices, mode))
            _require(orders[0] == orders[1])
            count.update(orders[0])
    return {"version": 1, "synthetic": True, "schedules": 2, "damages": len(_DAMAGE), "totals": totals}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
