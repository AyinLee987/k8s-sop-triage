"""Only synthetic pending queries. Older rows may reserve a request but never prove its result now."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_label_replay as sim

from scripts import service_label_dispatch as trial
from triage import service_decision, service_label_draft

_require = trial._require


def _past(name, expr, omit=False, mode="slice_port"):
    batch = trial._batch(name, "follow", False)
    sim.actions._expr(batch, 0, expr)
    fn = batch["tool_calls"][0]["function"]
    if omit:
        params = json.loads(fn["arguments"])
        del params["field_selector"]
        fn["arguments"] = json.dumps(params)
    slices = trial.lab._fixture(name, mode)["endpointslices"][0]
    return sim._history([batch], slices)[0]


def _pending(name, mode="aligned"):
    return sim._pending(("case", name, 0, mode, False), trial._BASE)


def collect():
    counts = Counter()
    for name in trial.backend._PORTS:
        current, slices = _pending(name)
        for compact in (False, True):
            for original in (False, True):
                for spaces in (False, True):
                    expr = trial._BASE if original else trial._LABELED
                    if spaces:
                        expr = expr.replace(".items[] |", "  .items[]|")
                    history = [*_past(name, expr, compact), *current]
                    draft = service_label_draft.prepare(history)
                    counts["collisions"] += 1
                    if draft.message is not None:
                        counts["accepted"] += 1
                        counts["original" if original else "candidate"] += 1
            prior = _past(name, trial._fixed(name, "follow", False)["jq_expr"], compact)
            history = [*prior, *current]
            draft = service_label_draft.prepare(history)
            _require(draft.state == "ready")
            done, _ = sim._history([*history[:-1], draft.message], slices)
            all_turns = service_decision.preview(done, name, budget=0).summary
            recent = service_decision.preview(done, name, budget=0, since_turn=2).summary
            _require(all_turns["need"] == "conflict" and recent["need"] == "matched")
            _require(recent["slice_basis"] == 4 and recent["window"]["earlier_fixed"] == ["slice"])
            counts["separate_window"] += 1
    return {"version": 1, "synthetic": True, "counts": counts}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
