"""Isolate one additional old API read from reviewing an already-paid observation."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from sop_redis_event_replay import tools_for
from sop_redis_peer_replay import CONTROLS, NEW, OLD, SECOND, fixture
from sop_redis_received_replay import _TIMINGS, exercise, request


def pair(case, witness, visible, *, limit=25):
    cluster = fixture(case, True)
    if witness == SECOND:
        # Keep all metadata, names, ages and prompt text fixed. Move only the log.
        cluster.logs[OLD], cluster.logs[SECOND] = cluster.logs[SECOND], cluster.logs[OLD]
    batches = [] if visible is None else [[request(visible, 0)]]
    before = None
    for read in (False, True):
        tools = tools_for(cluster)
        tools.budget.max_tool_calls = limit
        result, model, _ = exercise(cluster, batches, extra=read, tools=tools, duplicates=0)
        b = tools.budget
        calls = Counter(map(tuple, tools.runner.calls))
        if result.stop_reason != "submitted" or model.script or b.duplicate_calls:
            raise ValueError("unexpected interruption, unused script or repeat")
        d = result.diagnosis
        held = d.status == "undetermined"
        cited = all(any(line.startswith("Pod/" + name + " ") for line in d.evidence) for name in (NEW, witness))
        if held != cited or not held and (d.object or {}).get("kind") != "Secret":
            raise ValueError("missing citation or unexpected diagnosis")
        if not read:
            before = (model.seen, calls, held, b.tool_calls, b.model_calls)
            continue
        messages, initial, was_held, starting_tools, starts = before
        extra = list((calls - initial).elements())
        if (
            initial - calls
            or len(extra) > 1
            or starting_tools + len(extra) != b.tool_calls
            or model.seen != messages
            or b.model_calls != starts
            or was_held
            and (not held or extra)
        ):
            raise ValueError("unequal pair")
        if extra:
            (cmd,) = extra
            if (
                "logs" not in cmd
                or "--tail=60" not in cmd
                or "--previous" in cmd
                or len({OLD, SECOND}.intersection(cmd)) != 1
                or visible in cmd
            ):
                raise ValueError("wrong peer read")
        return Counter(
            pairs=1,
            before=int(was_held),
            after=int(held),
            extra=len(extra),
            gained=int(held and not was_held),
            no_change=int(bool(extra) and held == was_held),
            reads=sum(initial.values()),
            tools=starting_tools,
            replies=starts,
        ), messages


def collect():
    groups = {}
    for name, cases in (
        ("seen", [(c, w, w) for c, w in product(_TIMINGS, (OLD, SECOND))]),
        ("unseen", [(c, w, SECOND if w == OLD else OLD) for c, w in product(_TIMINGS, (OLD, SECOND))]),
        ("controls", [(c, OLD, SECOND) for c in CONTROLS]),
        ("no_observation", [(c, w, None) for c, w in product(_TIMINGS, (OLD, SECOND))]),
    ):
        combined = Counter()
        seen = {}
        for case, witness, visible in cases:
            counts, messages = pair(case, witness, visible)
            combined.update(counts)
            if name == "no_observation" and seen.setdefault(case, messages) != messages:
                raise ValueError("visible data reveals the position of the hidden error")
            if name == "unseen":
                quiet, plain = pair("quiet", witness, visible)
                if plain != messages or quiet["after"]:
                    raise ValueError("not identical before the additional read")
                combined["quiet_pairs"] += quiet["pairs"]
                combined["quiet_extra"] += quiet["extra"]
        groups[name] = combined
    return groups


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
