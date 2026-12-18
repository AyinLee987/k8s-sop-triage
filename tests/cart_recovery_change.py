"""Can the cart follow-up report a current match after reusing a Service read?"""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_cart_recovery_assist import _ROUTES, _prefix, _receipt, _send, flow
from test_service_decision import _exchange, _page


def trial(reason, old, current, refresh, reverse, *, fixed=False, budget=3):
    name = _ROUTES[reason]
    args, body = _page("service", old, service=name)
    if not fixed:
        args["field_selector"] = body["scope"]["field_selector"] = None
    a, b, _ = _exchange(args, body, "original-service")
    history = [a, b, *_prefix()]
    prior = deepcopy(history)
    calls = []

    def dispatch(batch):
        calls.append(deepcopy(batch))
        if len(calls) == 1:
            return _receipt(history, batch, [reason])
        return _send(history, batch, service=name, mode=current, reverse=reverse)

    result = flow.run(history, budget=budget, dispatch_batch=dispatch, since_turn=3 if refresh else None)
    assert result.service == name and history[: len(prior)] == prior
    assert result.offered == sum(len(m["tool_calls"]) for m in calls) <= budget
    return result


def replay():
    outcomes = {label: Counter() for label in ("reuse", "renew", "reserved")}
    for reason, old, new in product(_ROUTES, ("aligned", "selector"), ("aligned", "selector")):
        for label, stats in outcomes.items():
            pair = [
                trial(reason, old, new, label != "reuse", rev, fixed=label == "reserved")
                for rev in (True, False)
            ]
            assert pair[0] == pair[1]
            result = pair[0]
            summary = result.check.summary
            assert result.state == "checked"
            same = summary["need"] == "matched" and summary["selector"] == "matches"
            complete = summary["mapping"] == "verified" and summary["selector"] in ("matches", "different")
            stats.update(
                cases=1,
                calls=result.offered,
                changed=int(old != new),
                naive_wrong=int(complete and same != (new == "aligned")),
            )
            comparison = result.comparison
            stats[comparison.basis] += 1
            if comparison.matches is None:
                stats["held"] += 1
            else:
                stats["correct" if comparison.matches == (new == "aligned") else "wrong"] += 1
    return outcomes


if __name__ == "__main__":
    print(json.dumps(replay(), sort_keys=True))
