"""Compare stable snapshot reuse to normal follow-up planning, keeping the underlying pages fixed."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_label_replay as sim

from scripts import service_label_dispatch as trial
from triage import service_assist, service_decision

_require = trial._require
_GAPS = ("empty", "name", "protocol", "port")
_CONTROLS = ("aligned", "different", "unknown", "mixed", "partial_match", "partial_difference")


def _fixture(name, mode):
    initial, pages = trial.paged._inputs(name, "aligned" if mode in _GAPS else mode)
    if mode in _GAPS:
        for page in pages:
            ports = page[0]["ports"]
            if mode == "empty":
                ports.clear()
            else:
                del ports[0][mode]
    return initial, [row for page in pages for row in page]


def _history(name, mode, reverse):
    source, rows = _fixture(name, mode)
    prefix = sim.actions.task.cases._history(name, source, reverse)[:3]
    return sim._history([*prefix, trial._batch(name, "retry", True)], rows)[0]


def _counts(name, mode, reverse):
    h = _history(name, mode, reverse)
    before = deepcopy(h)
    dynamic = service_decision.preview(h, name, budget=1)
    stable = service_decision.preview(h, name, budget=1, stable_snapshot=True)
    _require(h == before and dynamic and stable)
    if mode not in _GAPS:
        _require(dynamic == stable and dynamic.summary["need"] == trial._NEED[mode])
        return Counter(controls=1)
    _require(len(dynamic.queries) == 1 and dynamic.summary["need"] == "slice")
    _require(not stable.queries and stable.summary["need"] == "review_port_values")
    _require(stable.summary["ready_ports"] == {"members": 2, "matched": 0, "different": 0, "unresolved": 2})
    _require(stable.summary["slice_basis"] == 3)
    offered = []
    check = service_assist.run(h, name, budget=1, dispatch_batch=offered.append, stable_snapshot=True)
    _require(not offered and check.state == "idle" and check.summary == stable.summary)
    # Same fixed objects, now served with the normal supplementary query.
    _, rows = _fixture(name, mode)
    extended, _ = sim._history([*h, trial._batch(name, "follow", False)], rows)
    linked = service_decision.link(h, name, extended[len(h) :], budget=1)
    _require(linked and linked["need"] == "slice" and linked["slice_basis"] == 4 and not linked["target_ready"])
    return Counter(gaps=1, stable_held=1, normal_requests=1, normal_still_unresolved=1)


def collect():
    total = Counter()
    for name in trial.backend._PORTS:
        for mode in (*_GAPS, *_CONTROLS):
            counts = _counts(name, mode, False)
            _require(counts == _counts(name, mode, True))
            total.update(counts)
    return {
        "version": 1,
        "synthetic": True,
        "services": len(trial.backend._PORTS),
        "orders": 2,
        "counts": total,
    }


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
