"""Private, retrospective test of scope-limited review on the frozen 24 FL records.

Prepare one new file, then provide it to each independent reader. Run again
with one --decision per reader. Never upload the packet or raw decisions.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_archived as archived
from scripts import redecision as trial
from triage import holmes_io, incident_revision, incident_scope
from triage.redecision import require


def _freeze():
    selected, full = {}, {}
    for case, history, _ in trial.histories():
        prefix = history[:-1]
        # The stored final message already has its token cache. No other
        # provider field is dropped. Use the full visible question as prompt.
        pending = {k: v for k, v in history[-1].items() if k != "token_count"}
        inputs = {
            "history": prefix,
            "pending": pending,
            "prompt": prefix[1]["content"],
            "compacted": False,
        }
        if incident_scope.review(prefix):
            full[case] = True
        if packet := incident_revision.prepare(**inputs):
            selected[case] = inputs, packet
    require(len(selected) == 1)
    materials = archived._materials()
    sizes = {
        case: len(incident_revision.encode(packet))
        for (case, arm), packet in materials.items()
        if arm == "coached"
    }
    require(sizes.keys() == full.keys() and selected.keys() <= sizes.keys())
    ((case, (inputs, packet)),) = selected.items()
    original = materials[case, "coached"]["draft"]
    return case, inputs, packet, original, sizes


def _read_one(inputs, packet, original, decision):
    require(decision.keys() == {"binding", "choice"})
    require(decision["binding"] == packet["binding"])
    require(decision["choice"] in ("separate", "keep", "uncertain"))
    proposal = incident_revision.preview(**inputs, response=decision)
    if decision["choice"] != "separate":
        require(proposal is None)
        return {"choice": decision["choice"], "preview": False}
    require(proposal is not None)
    index = proposal.summary["secondary_index"]
    roots = original["root_causes"]
    require(holmes_io._same_json(roots[index], proposal.separated))
    expected = {
        **original,
        "root_causes": roots[:index] + roots[index + 1 :],
        "explanation": packet["if_separate"],
    }
    require(holmes_io._same_json(proposal.report, expected))
    return {
        "choice": "separate",
        "preview": True,
        "retained_roots": len(expected["root_causes"]),
        "preserved_other_fields": True,
    }


def run(out, decisions):
    case, inputs, packet, original, sizes = _freeze()
    payload = incident_revision.encode(packet)
    summary = {
        "screened": len(trial.trajectory_cost.FILES),
        "prior_review_count": len(sizes),
        "prior_review_bytes": sum(sizes.values()),
        "selected": 1,
        "same_record_bytes": sizes[case],
        "payload_bytes": len(payload),
    }
    if out:
        require(not decisions)
        with os.fdopen(
            os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as f:
            f.write(payload)
        return summary
    require(decisions)
    readers = []
    for i, path in enumerate(decisions):
        require(not any(other.samefile(path) for other in decisions[:i]))
        readers.append(_read_one(inputs, packet, original, trial._read(path)))
    # Original marks are read after both the trigger and decisions are frozen.
    labels, snapshot = archived._history()
    require(len(labels) == summary["screened"])
    return {
        **summary,
        "readers": readers,
        "history": {
            "passed": sum(labels.values()),
            "passed_selected": int(labels[case + ".json"]),
            "snapshot": snapshot,
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path)
    group.add_argument("--decision", type=Path, action="append")
    args = parser.parse_args(argv)
    try:
        result = run(args.out, args.decision)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Could not verify the private incident revision.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
