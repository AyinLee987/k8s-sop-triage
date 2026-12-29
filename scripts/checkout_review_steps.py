"""R152: separate the first verifiable tool choices from the final report turn.

These are positions in a pinned investigation. A finding does not establish
that it caused any later statement, or even that it remained unresolved.
"""

from scripts import drift_error_scope, redecision, trajectory_cost
from triage import decision_drift, drift_self_review
from triage.redecision import require

_REPLY = {"address_index", "nested_port_iteration", "container_index"}


def _project(history, scope, actions):
    """Number requests in dispatch order, never in archive or reply order."""
    turns = [m for m in history if m["role"] == "assistant"]
    terminal = scope["decisions"]
    require(
        type(terminal) is int
        and terminal == len(turns) > 0
        and turns[-1] is history[-1]
        and not turns[-1].get("tool_calls")
    )
    origins = []
    for turn, msg in enumerate(turns[:-1], 1):
        calls = msg.get("tool_calls")
        require(type(calls) is list and calls)
        origins.extend([turn] * len(calls))
    require(type(scope["calls"]) is int and scope["calls"] == len(origins))

    found = {}
    for action in actions:
        require(
            type(action) is dict
            and {"issued", "turn", "kind", "verified_by", "verified_from"}
            <= action.keys()
        )
        n, turn, kind = action["issued"], action["turn"], action["kind"]
        verified = action["verified_from"]
        require(type(turn) is int and type(verified) is int and type(kind) is str)
        if n is None:
            # verified_actions also recognizes a non-tool, final-answer check.
            require(
                kind == "median_conflict"
                and turn == verified == terminal
                and action["verified_by"] == "draft"
            )
            continue
        reply = kind in _REPLY
        require(
            type(n) is int
            and 1 <= n <= len(origins)
            and n not in found
            and origins[n - 1] == turn
            and kind in drift_self_review._KINDS
            and kind != "other"
            and action["verified_by"] == ("reply" if reply else "draft")
            and verified == turn + int(reply)
        )
        found[n] = action
    first = min((a["turn"] for a in found.values()), default=None)
    issued = sorted(n for n, action in found.items() if action["turn"] == first)
    return {
        "terminal": terminal,
        "first": first,
        "issued": issued,
        "verified": [found[n]["verified_from"] for n in issued],
        "kinds": [found[n]["kind"] for n in issued],
        "all": len(found),
    }


def positions() -> dict[str, dict]:
    """Return aligned first-batch positions, including every tied request."""
    result = {}
    expected = {name.removesuffix(".json") for name in trajectory_cost.FILES}
    for case, history, archive in redecision.histories():
        require(case in expected and case not in result)
        report, scope = drift_error_scope._reconcile(history, archive)
        result[case] = _project(history, scope, decision_drift.verified_actions(report))
    require(result.keys() == expected and len(result) == 24)
    rows = result.values()
    require(sum(r["terminal"] for r in rows) == 475)
    require(sum(r["first"] is not None for r in rows) == 18)
    require(sum(len(r["issued"]) for r in rows) == 21)
    require(sum(r["all"] for r in rows) == 40)
    return result
