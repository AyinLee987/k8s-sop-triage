"""Describe two independent tool-coach batches in one jointly graded V4 packet.

Use one grader's complete result. No prompts, answers or archived tool requests
are opened. Matching the repeat number does not imply a shared random seed.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import compare_grades
from triage import feedback_observations, grading_feedback, grading_usage
from triage.feedback_pair_inputs import matched
from triage.feedback_pairs import transitions
from triage.grading import cause_credit, question


def _events(grade, link):
    complete = all(cause_credit(cause, link) is True for cause in grade["causes"])
    extra = bool(grade["extra"])
    return {
        "pass": grade["pass"],
        "strict_pass": grade["strict_pass"],
        "all_locations": all(cause["location"] == "对" for cause in grade["causes"]),
        "all_causes": complete,
        "extra": extra,
        "extra_with_all_causes": complete and extra,
        "json_ok": grade["json_ok"],
    }


def _arm(grades, group):
    questions = {question(code) for code in group}
    failures = {question(code) for code in group if not grades[code]["pass"]}
    return {
        **grading_feedback.exposure(group),
        "all_correct_questions": len(questions - failures),
        "extra_entries": sum(grades[code]["extra_count"] for code in group),
    }


def _paired_usage(grades, groups, batches, pairs):
    usage = grading_usage.report(grades, groups, batches)
    retried = {
        code for batch in batches.values() for code, record in batch.attempts.items() if record["attempts"] > 1
    }
    usage["retry_pairs"] = transitions(
        [(p.sid, p.condition, p.left in retried, p.right in retried) for p in pairs]
    )
    single = [
        (p.sid, p.condition, grades[p.left]["pass"], grades[p.right]["pass"])
        for p in pairs
        if p.left not in retried and p.right not in retried
    ]
    usage["pass_without_retries"] = transitions(single) if single else None
    return usage


def analyze(path, *, observation_sensitivity=False):
    grades, key = compare_grades.load(path)
    batches = compare_grades.checked_batches(key)
    left, right, pairs = matched(key, batches)
    groups = grading_feedback.groups(key)
    events = {code: _events(grade, key[code]) for code, grade in grades.items()}
    blocks = Counter((p.sid, p.condition) for p in pairs)
    report = {
        "version": 1,
        "design": "separate_runs_matched_by_registered_slot",
        "left": left,
        "right": right,
        "questions": len({p.sid for p in pairs}),
        "runs_per_arm": len(pairs),
        "condition_blocks": len(blocks),
        "slots_with_alternative_matches": sum(n for n in blocks.values() if n > 1),
        "arms": {name: _arm(grades, groups[name]) for name in (left, right)},
        "events": {
            field: transitions(
                [(p.sid, p.condition, events[p.left][field], events[p.right][field]) for p in pairs]
            )
            for field in events[pairs[0].left]
        },
    }
    if any(batch.attempts is not None for batch in batches.values()):
        report["usage"] = _paired_usage(grades, groups, batches, pairs)
    if observation_sensitivity:
        report["observations"] = feedback_observations.report(pairs, events, batches, key)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("grades", type=Path, help="a complete joint V4 grade file next to blind_key.json")
    parser.add_argument(
        "--observation-sensitivity", action="store_true",
        help="compare pass counts by initial monitor availability, requires a --bind-observation packet",
    )
    args = parser.parse_args(argv)
    try:
        report = analyze(args.grades, observation_sensitivity=args.observation_sensitivity)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError, OverflowError):
        detail = " Check --bind-observation receipts." if args.observation_sensitivity else ""
        parser.error("cannot match both policies. Check the joint grades, original plans and complete indices." + detail)
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
