"""Compare visible tool advice with frozen learning verdicts. No new grading or model calls."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    coach_opportunities,
    compare_grades,
    review_audit,
    tool_coach_replay,
    trajectory_cost,
)
from triage import grading, holmes_io

_SIGNALS = {
    "hint": lambda s: s["hints"] > 0,
    "preview": lambda s: s["previews"] > 0,
    "multiple_decisions": lambda s: s["decisions"] >= 2,
    "early_preview": lambda s: s["early_previews"] > 0,
}
_OUTCOMES = ("failed_only", "passed_only", "both", "neither", "unavailable")


def _require(condition):
    if not condition:
        raise ValueError("inconsistent learning cohort")


def screen(raw, *, matched_budgets=False):
    """Freeze both decision streams without a filename, grade or blind key."""
    audit = tool_coach_replay.review(raw, query_arguments=True, feedback_only=True)
    extra = audit["query_arguments"]
    rows = audit["rows"] + extra["rows"]
    _require(len({r["issued"] for r in rows}) == len(rows))
    _require(len({r["call"] for r in rows}) == len(rows))
    ready = (
        audit["reference"] == extra["reference"] == "ready"
        and not (audit["reference_only"] or extra["reference_only"])
        and all(r["also_localized"] is True for r in rows)
    )
    result = {
        "ready": ready,
        "hints": len(rows),
        "v1_hints": len(audit["rows"]),
        "earlier_than_v1": extra["first_vs_v1"] == "earlier",
        "previews": sum(r["action"] == "preview" for r in rows),
        "manual": sum(r["action"] == "manual" for r in rows),
        "decisions": len({r["visible_from"] for r in rows}),
        "early_hints": sum(not r["at_final"] for r in rows),
        "early_previews": sum(r["action"] == "preview" and not r["at_final"] for r in rows),
    }
    if matched_budgets:
        result["boundaries"] = coach_opportunities.freeze(holmes_io.history(raw), rows)
    return result


def _by_question(screens, labels):
    _require(screens and screens.keys() == labels.keys())
    questions = defaultdict(list)
    for name, row in screens.items():
        match = isinstance(name, str) and re.fullmatch(r"(FL[0-9]{2})-r[123]\.json", name)
        _require(match and type(labels[name].get("passed")) is bool and type(row.get("ready")) is bool)
        _require(
            all(
                holmes_io.valid_counter(row.get(k))
                for k in ("hints", "previews", "early_previews", "decisions")
            )
        )
        _require(row["early_previews"] <= row["previews"] <= row["hints"])
        _require(row["decisions"] <= row["hints"] and bool(row["decisions"]) == bool(row["hints"]))
        questions[match[1]].append(name)
    _require(all(len(group) == 3 for group in questions.values()))
    return questions


def _outcome(failed, passed, signal):
    if not failed["ready"] or not passed["ready"]:
        return "unavailable"
    if signal(failed):
        return "both" if signal(passed) else "failed_only"
    return "passed_only" if signal(passed) else "neither"


def _counts(names, labels):
    failed = [labels[n] for n in names if not labels[n]["passed"]]
    extras = [label for label in failed if label["extra"]]
    return {
        "questions": len({n.split("-")[0] for n in names}),
        "runs": len(names),
        "passed": len(names) - len(failed),
        "failed": len(failed),
        "failed_questions": len({n.split("-")[0] for n in names if not labels[n]["passed"]}),
        "failed_with_extra": len(extras),
        "all_found_with_extra": sum(set(label["fates"]) == {"找到"} for label in extras),
    }


def summarize(screens, labels, *, matched_budgets=False):
    """Count every opposite-outcome pair within a question. Repeats are not independent trials."""
    questions = _by_question(screens, labels)
    winners = Counter()
    pairs = {k: dict.fromkeys(_OUTCOMES, 0) for k in _SIGNALS}
    for group in questions.values():
        passed = [screens[n] for n in group if labels[n]["passed"]]
        winners[len(passed)] += 1
        for name in group:
            if not labels[name]["passed"]:
                for peer in passed:
                    for key, signal in _SIGNALS.items():
                        pairs[key][_outcome(screens[name], peer, signal)] += 1

    ready = {name: row for name, row in screens.items() if row["ready"]}
    result = {
        **_counts(screens, labels),
        "mixed_questions": winners[1] + winners[2],
        "questions_by_pass_count": {str(i): winners[i] for i in range(4)},
        "unavailable": _counts(screens.keys() - ready.keys(), labels),
        "signals": {
            k: _counts([n for n, row in ready.items() if signal(row)], labels) for k, signal in _SIGNALS.items()
        },
        "pairs": pairs,
    }
    if matched_budgets:
        result["matched_budgets"] = coach_opportunities.summarize(questions, screens, labels)
    return result


def _exposure(screens, labels):
    """Present alert volume alongside opportunities per investigation, even for original passes."""
    counters = ("hints", "v1_hints", "previews", "decisions", "early_hints", "early_previews")
    groups = {}
    for outcome, passed in (("passed", True), ("failed", False)):
        rows = [s for n, s in screens.items() if labels[n]["passed"] == passed]
        groups[outcome] = {
            **{field: sum(s[field] for s in rows) for field in counters},
            "unverified_hints": sum(s["hints"] for s in rows if not s["ready"]),
        }
    return groups


def collect(*, matched_budgets=False):
    files = trajectory_cost.FILES
    sources = tuple(trajectory_cost.sources(trajectory_cost.DEFAULT))
    _require(files and tuple(p.name for p in sources) == files and len(set(files)) == len(files))
    screens, digests = {}, {}
    for path in sources:
        payload = holmes_io.read_payload(path)
        raw = holmes_io.parse_object(payload)
        screens[path.name] = screen(raw, matched_budgets=matched_budgets)
        digests[path.name] = sha256(payload).hexdigest()

    # Only now may labels be opened. Neither trial version has access to them.
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json")
    labels = review_audit.match(list(grades.values()), key, files)
    checked = 0
    for code, link in key.items():
        name = f"{grading.question(code)}-r{link['repeat']}.json"
        if "answer_sha256" in link:
            _require(digests[name] == link["answer_sha256"])
            checked += 1

    result = summarize(screens, labels, matched_budgets=matched_budgets)
    ready = {n: s for n, s in screens.items() if s["ready"]}
    for group, signal in (
        ("early_hint", lambda s: s["early_hints"] > 0),
        ("earlier_than_v1", lambda s: s["earlier_than_v1"]),
        ("manual_only", lambda s: s["manual"] > 0 and s["hints"] == s["manual"]),
        ("no_hint", lambda s: s["hints"] == 0),
    ):
        result["signals"][group] = _counts([n for n, s in ready.items() if signal(s)], labels)
    return {
        "version": 1,
        "source": "fixed_learning_replay",
        "source_digests_checked": checked,
        **result,
        "exposure": _exposure(screens, labels),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--matched-budgets", action="store_true", help="compare whole prefixes of paired repeats")
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new filename")
    try:
        result = collect(matched_budgets=args.matched_budgets)
        payload = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(payload)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError, RecursionError):
        cli.exit(2, "Cannot verify the learning cohort or save the aggregate.\n")
    print(json.dumps({k: result[k] for k in ("runs", "questions", "passed", "failed")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
