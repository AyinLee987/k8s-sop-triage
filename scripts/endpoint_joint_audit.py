"""Count observable joint failures at the reply boundary. No historical query is executed."""

from __future__ import annotations

import json
import re
from collections import Counter

from scripts import endpoint_joint_controls as fixtures
from scripts import redecision
from triage import (
    endpoint_dispatch,
    endpoint_progress,
    endpoint_retry,
    endpoint_slice_preview,
    tool_coach,
)
from triage.redecision import require


def _tokens(expression):
    """Fixture comparison only. Preserve literals, variable names and token boundaries."""
    return re.findall(r'"(?:\\.|[^"\\])*"|\$?[a-zA-Z_][a-zA-Z_0-9]*|==|!=|\S', expression)


def joints(messages):
    offers = {v.summary["issued"]: v for v in tool_coach.advise(messages)}
    previews = list(endpoint_slice_preview.joint_at_decision(messages))
    for item in tool_coach._arrivals(messages):
        action = endpoint_retry._request(item[1], item[0]["issued"], item[0]["turn"])
        if not action:
            continue
        packet = endpoint_progress._packet(*item)
        if not packet or packet[1].get("issue") != "address_index":
            yield "other", None
            continue
        action, observation, _, plan = packet
        require(plan and plan.params and offers[action.call].params == plan.params)
        if not action.shape.port_key:
            yield "single", None
            continue
        keys = [
            expr
            for expr in fixtures.TEMPLATES
            if endpoint_dispatch._key(fixtures.params(expr)) == endpoint_dispatch._key(action.params)
        ]
        (expr,) = keys
        # Both plans were generated from supported projections. The dispatch parser does
        # not parse variables, so do not treat matching tokens as authority to reuse a result.
        require(_tokens(fixtures.bound(expr).params["jq_expr"]) == _tokens(plan.params["jq_expr"]))
        choice = previews.pop(0)
        require(choice.summary["issued"] == action.call and choice.summary["turn"] == action.turn)
        require(choice.summary["visible_from"] == observation["visible_from"])
        if choice.params:
            require(fixtures.targets(choice.params["jq_expr"]) == fixtures.targets(expr))
            require({**choice.params, "jq_expr": expr} == fixtures.params(expr))
        yield (
            "joint",
            {
                "issued": action.call,
                "turn": action.turn,
                "visible": observation["visible_from"],
                "targets": fixtures.targets(expr),
                "alternative": choice.summary["decision"],
            },
        )
    require(not previews)


def run():
    totals = Counter()
    retained = []
    # Count visible markers only. Text matching alone cannot prove why output was dropped.
    markers = {"messages": 0, "limit_text": 0, "saved_text": 0}
    for _, history, _ in redecision.histories():
        for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
            if endpoint_retry._request(req, pos["issued"], pos["turn"]):
                markers["messages"] += 1
                markers["limit_text"] += "The tool call result is too large to return:" in reply["content"]
                markers["saved_text"] += "Saved to:" in reply["content"]
        totals["cases"] += 1
        positions = [i for i, m in enumerate(history) if m["role"] == "assistant"]
        originals = []
        for i in positions:
            for kind, item in joints(history[:i]):
                totals[kind] += 1
                if kind == "joint":
                    originals.append((i, item))
        # Separate retrospective pass, deliberately after sealing the origins.
        for start, item in originals:
            updates = []
            for i in positions:
                if i <= start:
                    continue
                for group in endpoint_progress.at_decision(history[:i]):
                    if item["issued"] not in {row["issued"] for row in group["errors"]}:
                        continue
                    require(group["targets"] == list(item["targets"]))
                    updates.extend(
                        {"issued": p["issued"], "fields": p["fields"]}
                        for p in group["pages"]
                        if p["issued"] in group["new_pages"] and p["turn"] >= item["visible"]
                    )
            retained.append({**item, "later": updates})
    require(markers["messages"] == sum(totals[k] for k in ("other", "single", "joint")))
    return {"counts": dict(totals), "joint": retained, "markers": markers}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
