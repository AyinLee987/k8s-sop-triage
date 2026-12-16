"""Compare the frozen learning index's legacy keyword flags with final blind verdicts.

Positive means auto_correct was true or the named primary-cause hit list was
nonempty. Each table counts every final investigation once, including zero usage.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import compare_grades, review_audit
from triage import grading_feedback
from triage.grading import question
from triage.holmes_io import valid_counter


def _signals(grade):
    if not isinstance(grade, dict) or "keyword_status" in grade or type(grade.get("auto_correct")) is not bool:
        raise ValueError("expected the original boolean keyword screen")
    signals = {"auto_correct": grade["auto_correct"]}
    for field in ("cause_hits", "evidence_hits"):
        hits = grade.get(field)
        if not isinstance(hits, list) or not all(isinstance(word, str) and word.strip() for word in hits):
            raise ValueError("invalid primary keyword hits")
        signals[field] = bool(hits)
    return signals


def _matrix():
    return {
        status: {verdict: {"count": 0, "total_tokens": 0} for verdict in ("pass", "fail")}
        for status in ("positive", "negative")
    }


def summarize(batch, labels):
    """Keep the stored decisions intact. Never infer an unknown value from an empty field."""
    if not labels or batch.rows.keys() != batch.tokens.keys():
        raise ValueError("incomplete keyword audit")
    tables = {field: _matrix() for field in ("auto_correct", "cause_hits", "evidence_hits")}
    questions, seen, settings = set(), set(), set()
    passes = total = 0
    for code, row in batch.rows.items():
        sid, repeat = question(code), row.get("repeat")
        if (
            row.get("scenario") != sid
            or type(repeat) is not int
            or repeat < 1
            or row.get("frame") not in ("prod", "none")
            or type(row.get("metrics")) is not bool
            or row.get("prompt_version") != "v4"
            or row.get("noise") != []
        ):
            raise ValueError("incompatible learning indices")
        settings.add((row["frame"], row["metrics"]))
        name = f"{sid}-r{repeat}.json"
        if name not in labels or name in seen:
            raise ValueError("unknown or duplicate investigation")
        seen.add(name)
        questions.add(sid)
        passed, tokens = labels[name].get("passed"), batch.tokens[code]
        if type(passed) is not bool or not valid_counter(tokens):
            raise ValueError("unknown final verdict or token usage")
        passes += passed
        total += tokens
        for field, positive in _signals(row.get("grade")).items():
            cell = tables[field]["positive" if positive else "negative"]["pass" if passed else "fail"]
            cell["count"] += 1
            cell["total_tokens"] += tokens
    if seen != labels.keys() or len(settings) != 1:
        raise ValueError("incomplete or inconsistent learning cohort")
    return {
        "questions": len(questions),
        "runs": len(seen),
        "passes": passes,
        "total_tokens": total,
        **tables,
    }


def collect():
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json")
    labels = review_audit.match(list(grades.values()), key)
    if grading_feedback.groups(key).keys() != {grading_feedback.NONE}:
        raise ValueError("expected the original learning cohort")
    (batch,) = compare_grades.checked_batches(key).values()
    return summarize(batch, labels)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.parse_args(argv)
    try:
        report = collect()
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError):
        cli.error("cannot verify the original keyword screen and final learning verdicts")
    print(json.dumps(report, allow_nan=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
