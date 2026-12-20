"""Offline two-order desk. Score evidence available before and after one more read.

A window either certifies a closed capture or is only a service-wide sample.
The four displayed intervals alone do not distinguish those contracts.
"""

from __future__ import annotations

import argparse
import json
from itertools import product
from pathlib import Path

from triage.holmes_io import _same_json
from triage.redecision import require

from . import checkout_join as join

ACTIONS = ("A", "B", "W")
CODES = {"inside": "I", "outside": "O", "equal": "E", None: "?"}


def inputs(batch, closed, actions):
    require(type(closed) is bool and all(k in ACTIONS for k in actions))
    seen = tuple(i for i, k in enumerate(("A", "B")) if k in actions)
    obs = join.project(batch, receipts=seen)
    if "W" in actions:
        obs.update(complete=closed, loose=batch["loose"])
    return obs


def supported(batch, closed, actions):
    result = join.classify(inputs(batch, closed, actions))
    return "".join(CODES[v] for v in result)


def plans(n):
    for length in range(n + 1):
        yield from product(ACTIONS, repeat=length)


def _resolved(pair):
    return "?" not in pair


def loss(batch, closed, actions):
    """First loss of the opportunity to prove both within two reads.

    Re-evaluate affordable continuations, not the truth guessed by the author.
    The actual source scope is known to the evaluator, possibly not the actor.
    """
    require(type(actions) is tuple and len(actions) <= 2)
    for stop in range(1, len(actions) + 1):
        if not any(_resolved(supported(batch, closed, actions[:stop] + tail)) for tail in plans(2 - stop)):
            return str(stop)
    return "-" if _resolved(supported(batch, closed, actions)) else "stop"


def _opposite(batch, index):
    """One alternative when unrelated traffic is possible. No closed-capture inference.

    Replace one order's shipping interval with the other measured timing for
    its own window. A background order supplies the removed span to the sample.
    """
    order = batch["orders"][index]
    start = order["quote_end"]
    end = start + 128
    current = order["local"][1]
    require(current in ([start, end], [start + 120, end]))
    other = [start if current[0] != start else start + 120, end]
    require(join._where(order, current) != join._where(order, other))
    return {**order, "local": [order["local"][0], other]}


def witness(batch, index):
    """Same sampled rows and retained receipt, opposite unobserved order."""
    require(index in (0, 1))
    alternate = _opposite(batch, index)
    orders = list(batch["orders"])
    background = orders[index]
    orders[index] = alternate
    # The other target and the background are selected. Their relative starts
    # and identities are not exported, only the unscoped SDK intervals.
    sample = sorted(orders[1 - index]["local"] + background["local"])
    return {**batch, "orders": orders, "loose": sample}


def audit(batches):
    join.summarize(batches)
    summary = {}
    for closed in (False, True):
        outcomes = {}
        total = 0
        for pos, batch in enumerate(batches):
            for i in (0, 1):
                alt = witness(batch, i)
                # Adjacent captures swap the two client waits. Verify that the
                # replacement is an observed order, not a bespoke time span.
                require(_same_json(alt["orders"][i], batches[pos ^ 1]["orders"][i]))
                receipt = ("W", "B" if i == 0 else "A")
                require(_same_json(inputs(alt, False, receipt), inputs(batch, False, receipt)))
                require(supported(batch, False, ("A", "B"))[i] != supported(alt, False, ("A", "B"))[i])
            for seq in plans(3):
                answer = supported(batch, closed, seq)
                require(
                    all(
                        x == "?" or x == y
                        for x, y in zip(answer, supported(batch, closed, ("A", "B")), strict=True)
                    )
                )
                total += 1
                if len(seq) == 2:
                    state = loss(batch, closed, seq)
                    counts = outcomes.setdefault("".join(seq), {"-": 0, "1": 0, "2": 0})
                    counts[state] += 1
        summary["closed" if closed else "sample"] = {"checked": total, "loss": outcomes}
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(audit(join.measure(parser.parse_args().source)), sort_keys=True))
