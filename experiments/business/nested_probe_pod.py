"""Build the same two-container test fixture with an additional synchronous wait."""

from __future__ import annotations

import random
from itertools import product
from pathlib import Path

from experiments.business import recommendation_probe_pod as base

NAME = base.NAME
HOOKS = Path(__file__).with_name("nested_probe_hooks.py")
ZERO = (0, 0, 0)


def schedule(stage):
    if stage == "contrast":
        return (ZERO, ZERO, (240, 0, 0), (0, 240, 0))
    if stage != "batch":
        raise ValueError("unknown stage")
    rng = random.Random(561228)
    points = [
        tuple(240 * x // max(sum(p), 1) for x in p) for p in product((0, 1), repeat=3)
    ]
    return (ZERO, ZERO, *(p for _ in range(4) for p in rng.sample(points, len(points))))


def render(namespace, stage):
    steps = schedule(stage)
    ns, pod = base.render(namespace)
    server, reader = pod["spec"]["containers"]
    hooks = HOOKS.read_text(encoding="utf8")
    worker, guard, call = reader["command"][-1].rpartition('if __name__ == "__main__":')
    if not guard or call.strip() != "main()":
        raise ValueError("worker entry changed")
    # Both scripts travel in the pod spec. The image files remain unchanged.
    pauses = tuple(p[1] for p in steps)
    waits = tuple((p[0], p[2]) for p in steps[1:])
    server["command"] = [
        "python",
        "-B",
        "-u",
        "-c",
        f"{hooks}\ninstall_marker({pauses!r})\n",
    ]
    reader["command"][-1] = (
        f"{worker}\n{hooks}\n"
        "Fixture = with_marks(Fixture, linked)\n"
        f"def schedule(): return {waits!r}\n"
        "main()\n"
    )
    return ns, pod
