"""Compare fixed and adaptive cart decisions, scoring only evidence on the chosen path."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from itertools import permutations
from pathlib import Path

from scripts import cart_replan_score as judge
from scripts import cart_replan_session as driver
from triage import holmes_io

_OUTCOMES = ("complete", "partial", "abstain", "miss", "unsupported")


def _require(ok):
    if not ok:
        raise ValueError("unexpected cart policy result")


def _summary(tapes, results):
    _require(set(results) == set(range(len(tapes))))
    counts = Counter()
    first = set()
    for i, tape in enumerate(tapes):
        path, answer = results[i]
        first.add(path[:1])
        status = judge.score(tape, path, answer)
        counts[status] += 1
        counts["extra_reads"] += len(path)
        if status == "complete" and path[-1] == answer["service"]:
            counts["rpc_before_service"] += 1
    _require(len(first) == 1)
    (start,) = first
    return {
        "first": start[0] if start else None,
        **{key: counts[key] for key in (*_OUTCOMES, "extra_reads", "rpc_before_service")},
    }


def _visible(tape, path):
    pages = {k: tape["pages"][k] for k in ("entry", *path)}
    return judge.best_visible(pages, path)


def _fixed(tapes, path):
    return {i: (path, _visible(tape, path)) for i, tape in enumerate(tapes)}


def _policy(tapes, first):
    """Use the returned RPC to pick a Service. If still unresolved, try open at most once."""
    results = {}
    for i, tape in enumerate(tapes):
        path = (first,)
        evidence = _visible(tape, path)
        if "rpc" in evidence:
            path += (evidence["rpc"].split(".")[0],)
        elif first != "open":
            path += ("open",)
        results[i] = (path, _visible(tape, path))
    return results


def compare(tapes):
    fixed = []
    # For each first action and first visible observation, bound how many
    # complete answers *any* single second choice could make possible.
    attainable = defaultdict(lambda: Counter())
    for path in permutations(driver.ACTIONS, 2):
        results = _fixed(tapes, path)
        fixed.append({"path": path, **_summary(tapes, results)})
        for i, (_, answer) in results.items():
            if "service" in answer:
                content = tapes[i]["pages"][path[0]]["reply"]["content"]
                attainable[path[0], content][path[1]] += 1
    adaptive = []
    for first in driver.ACTIONS:
        upper = sum(max(v.values()) for (name, _), v in attainable.items() if name == first)
        result = _summary(tapes, _policy(tapes, first))
        _require(result["complete"] == upper and not result["unsupported"])
        adaptive.append({**result, "complete_upper_bound": upper})
    return {
        "fixed": fixed,
        "adaptive": adaptive,
        "best_fixed": max(x["complete"] for x in fixed),
        "best_adaptive": max(x["complete"] for x in adaptive),
    }


def evaluate(tapes, hint, decisions):
    session = driver.replay(tapes, hint, decisions)
    _require(session.observation() == {"done": True})

    def size(i, name):
        key = "tagged" if name == "entry" and hint else "reply"
        return len(tapes[i]["pages"][name][key]["content"].encode("utf8"))

    return {
        "hint": hint,
        "decisions": len(decisions),
        **_summary(tapes, session.results),
        "entry_bytes": sum(size(i, "entry") for i in session.results),
        "extra_bytes": sum(size(i, name) for i, (path, _) in session.results.items() for name in path),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--trials", type=Path)
    args = parser.parse_args(argv)
    try:
        tapes = driver.load(args.capture)
        if args.trials:
            rows = holmes_io.parse_object(args.trials.read_bytes())["trials"]
            results = []
            for row in rows:
                _require(type(row["hint"]) is bool)
                results.append(evaluate(tapes, row["hint"], row["decisions"]))
            data = {"capture": driver.CAPTURE, "trials": results}
            brief = results
        else:
            data = {"capture": driver.CAPTURE, **compare(tapes)}
            brief = {k: v for k, v in data.items() if k.startswith("best_")}
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(json.dumps(data, indent=2, allow_nan=False) + "\n")
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        parser.exit(2, "Could not evaluate cart decisions.\n")
    print(json.dumps(brief))


if __name__ == "__main__":
    main()
