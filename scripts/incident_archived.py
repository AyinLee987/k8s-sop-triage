"""Give two reviewers the same original HolmesGPT diagnosis and visible evidence.

The original JSON stays in the private inputs. Only independently returned
answers go to the blind judge. Do not treat historical marks as new labels.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_recheck as review
from scripts import redecision as trial
from triage import feedback_pairs, holmes_io, incident_scope, trajectory
from triage.redecision import digest, require


def _original(raw, history):
    text = raw["result"]
    require(not holmes_io.terminal_problem(raw, text))
    require(holmes_io._same_json(holmes_io.evidence_history(raw), history))
    require(history[-1]["role"] == "assistant" and text == history[-1]["content"])
    # Preserve the exact terminal object, even if there is an earlier,
    # non-JSON code sample. Never pull a draft from the preceding prose.
    stripped = text.strip()
    fence = holmes_io.json_fence(stripped)
    require(fence and not stripped[fence.end:].strip())
    require(stripped.lower().count("\x60\x60\x60json") == 1)
    final = holmes_io.parse_object(stripped[fence.body_start : fence.body_end])
    require(holmes_io._same_json(trajectory.parse_report(raw), final))
    require(final.keys() == {"root_causes", "not_causes", "unexplained", "explanation"})
    return final


def _materials():
    cases = review._sample()
    packets = {}
    for case, history, _ in trial.histories():
        if case not in cases:
            continue
        base, prefix = cases[case]
        require(holmes_io._same_json(history[:-1], prefix))
        note = incident_scope.review(prefix, compacted=False)
        require(note and note["through_turn"] == base["events"][-1]["turn"])
        path = trial.trajectory_cost.DEFAULT / (case + ".json")
        raw = holmes_io.read_response(path)
        original = _original(raw, history)
        for arm in ("plain", "coached"):
            packets[case, arm] = {
                **base,
                "draft": original,
                "review": [note["advice"]] if arm == "coached" else [],
            }
    require(len(packets) == 2 * len(cases))
    return packets


def distribute(folder):
    return review._assign(
        folder, [(case, arm, packet) for (case, arm), packet in _materials().items()]
    )


def collect(folder, binding):
    materials = _materials()
    answers = review._read_group(folder, binding, materials)
    pairs = []
    for (case, arm), packet in materials.items():
        if arm != "plain":
            continue
        sid, repeat = case.split("-r")
        pairs.append(
            {
                "sid": sid,
                "repeat": int(repeat),
                "prefix": digest(
                    {k: packet[k] for k in ("question", "events", "draft")}
                ),
                "plain": answers[case, "plain"],
                "coached": answers[case, "coached"],
            }
        )
    return pairs


def _history():
    # Imported only after a complete independent judgment has been verified.
    from scripts import review_queue_audit, trajectory_cost

    screens, digests = {}, {}
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        payload = holmes_io.read_payload(path)
        usage, _ = trajectory_cost.audit(holmes_io.parse_object(payload))
        screens[path.name] = {"total_tokens": usage["total_tokens"]}
        digests[path.name] = hashlib.sha256(payload).hexdigest()
    labels, checks = review_queue_audit.checked_grades(
        screens, digests, verify_snapshot=True
    )
    return {name: row["passed"] for name, row in labels.items()}, checks["snapshot"]


def compare(pairs, folder, grades):
    score, key = review.verified_score(pairs, folder, grades)
    original, snapshot = _history()
    for pair in score["pairs"]:
        link = key["pairs"][pair["pair"]]
        name = f"{link['sid']}-r{link['repeat']}.json"
        pair["original_pass"] = original[name]
    # Different judges graded the historical answers. Keep this accounting
    # separate from the direct plain/coached comparison based on one sheet.
    score["history"] = {
        "snapshot": snapshot,
        "runs": len(original),
        "passed": sum(original.values()),
    }
    score["from_history"] = {
        arm: feedback_pairs.transitions(
            (p["question"], p["pair"], p["original_pass"], p[arm]["pass"])
            for p in score["pairs"]
        )
        for arm in ("plain", "coached")
    }
    return score


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--binding")
    parser.add_argument("--marking", type=Path)
    parser.add_argument("--grades", type=Path)
    args = parser.parse_args()
    try:
        require(bool(args.binding) == bool(args.marking))
        require(not args.grades or args.marking)
        if not args.marking:
            result = distribute(args.folder)
        else:
            pairs = collect(args.folder, args.binding)
            result = (
                compare(pairs, args.marking, trial._read(args.grades))
                if args.grades
                else review.mark(pairs, args.marking)
            )
    except (
        ValueError,
        KeyError,
        OSError,
        IndexError,
        OverflowError,
        TypeError,
        RecursionError,
    ):
        parser.exit(2, "Could not verify the archived incident review.\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
