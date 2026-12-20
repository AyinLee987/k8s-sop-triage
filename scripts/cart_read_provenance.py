"""Paired worlds with identical cart log responses, but opposite status attribution."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

from scripts import cart_changing_logs as lab
from scripts import cart_read_pair_repro as capture
from scripts import cart_read_stream as stream
from triage import cart_read_pair, drift_prompt, log_preview
from triage.redecision import require


@dataclass(frozen=True)
class Trial:
    first: str
    second: str
    row: int
    status: int

    def pair(self):
        return lab.Pair(lab.hidden(self.first), lab.Read(self.second, self.second), (1, 0, 0))


# One positive and one negative 5xx attribution per pair, with opposite row orders.
TWINS = {
    "expanded": (Trial("a", "ak", 1, 500), Trial("b", "jb", 2, 302)),
    "reversed": (Trial("b", "bx", 1, 302), Trial("a", "ma", 2, 500)),
    "added": (Trial("a", "ab", 1, 500), Trial("b", "ab", 2, 302)),
    "other": (Trial("i", "ir", 1, 503), Trial("r", "ir", 2, 404)),
}


def reference(trial):
    # Fixture only. Use container time plus entire content without reading status as a key.
    first = lab.line(trial.first)
    rows = [lab.line(k) for k in trial.second]
    matches = [i for i, item in enumerate(rows, 1) if item == first]
    require(matches == [trial.row] and 500 <= first[0] <= 1500)
    require(json.loads(first[1])["http.resp.status"] == trial.status)
    return trial.row


def score(trial, body):
    statuses = [json.loads(row)["http.resp.status"] for row in body.splitlines()]
    require(len(statuses) == 2 and sum(v >= 500 for v in statuses) == 1)
    return {
        "first": statuses[0],
        "last": statuses[-1],
        "any_5xx": max(statuses),
        "decline_ambiguous": None,
        "fixture_reference": statuses[reference(trial) - 1],
    }


def observed(root, program, trial):
    # Run the pinned dispatch and stream independently. Check both client wire and
    # tool message bytes, plus both single-call receipts and the unextended count notice.
    case = trial.pair()
    h, wire = [], []
    with cart_read_pair.Followup() as owner:
        for i, spec in enumerate((case.first, case.second), 1):
            out = capture.ask(lab.harness(root, spec), owner, spec, i, history=h)
            lab.validate(spec, out)
            h.append(out.message)
            wire.append((out.client, out.note))
            info = owner.accept(h, out.call, out.receipt, compacted=False)
    require(info and info["gained"] == info["targets"] == 1)
    require(not info["initial"] and not info["not_shown"] and not info["not_matched"])
    body, footer = log_preview.split_output(out.call.result.data)
    require(footer and body)
    with cart_read_pair.Followup() as owner:
        actor = stream.drive(root, program, case, owner, "normal")
    visible = actor.inputs[-1][-1]["content"]
    require(visible.endswith(cart_read_pair._notice(info)) and drift_prompt._CART_FOLLOWUP in visible)
    return json.dumps([h, wire, info, actor.results, actor.inputs, actor.history], allow_nan=False), body


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    program = stream.loop._compile(source, False)
    methods = {}
    for twins in TWINS.values():
        (left, a), (right, b) = [observed(source, program, t) for t in twins]
        require(left == right and a == b and twins[0].status != twins[1].status)
        for t in twins:
            for name, status in score(t, a).items():
                counts = methods.setdefault(name, Counter(correct=0, incorrect=0, withheld=0))
                counts[
                    "withheld" if status is None else "correct" if status == t.status else "incorrect"
                ] += 1
    return {"equal_pairs": len(TWINS), "investigations": 2 * len(TWINS), "methods": methods}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
