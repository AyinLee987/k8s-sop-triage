"""Measure card-refusal coverage independently of the incident review's V4 grades.

Give a trusted local reader only the private --out file. Return its digest and
one labels entry per answer, with four booleans: mentions (card refusal),
explains (links refusal to order failure or HTTP 500), as_cause (lists refusal
itself as a cause), separate (explicitly distinguishes failure from latency).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision as trial
from triage import feedback_pairs, grading
from triage import redecision_grades as blind
from triage.redecision import digest, require

_FIELDS = ("mentions", "explains", "as_cause", "separate")


def _report(answers, key, arms, response):
    require(
        response.keys() == {"digest", "labels"}
        and response["digest"] == digest(answers)
    )
    labels = response["labels"]
    require(type(labels) is dict and labels.keys() == answers.keys())
    for row in labels.values():
        require(type(row) is dict and row.keys() == set(_FIELDS))
        require(all(type(value) is bool for value in row.values()))

    # A single reading can apply to several arms or repeats of the same question.
    pairs = [
        {
            "pair": name,
            "question": grading.question(entry["plain"]),
            **{arm: dict(labels[entry[arm]]) for arm in arms},
        }
        for name, entry in sorted(
            key["pairs"].items(), key=lambda item: int(item[0][1:])
        )
    ]

    def compare(left, right):
        return {
            field: feedback_pairs.transitions(
                (p["question"], p["pair"], p[left][field], p[right][field])
                for p in pairs
            )
            for field in _FIELDS
        }

    report = {
        "questions": len({p["question"] for p in pairs}),
        "runs_per_arm": len(pairs),
        "distinct_answers": len(answers),
        "arms": {
            arm: {field: sum(p[arm][field] for p in pairs) for field in _FIELDS}
            for arm in arms
        },
        "events": compare("plain", "coached"),
        "pairs": pairs,
    }
    if "draft" in arms:
        report["from_draft"] = {
            arm: compare("draft", arm) for arm in ("plain", "coached")
        }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mark_dir", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path, help="new file in a private directory")
    action.add_argument("--labels", type=Path, help="reader's complete JSON response")
    args = parser.parse_args(argv)
    try:
        folder = args.mark_dir
        require(
            not folder.is_symlink()
            and not getattr(folder, "is_junction", lambda: False)()
        )
        sheet = trial._read(folder / "sheet.json")
        key = trial._read(folder / "key.json")
        arms = blind._verify(sheet, key)
        answers = sheet["answers"]
        if args.out is not None:
            trial._write(args.out, {"answers": answers, "digest": digest(answers)})
            result = {"distinct_answers": len(answers)}
        else:
            result = _report(answers, key, arms, trial._read(args.labels))
    except (
        ValueError,
        KeyError,
        OSError,
        TypeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Could not verify the incident coverage review.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
