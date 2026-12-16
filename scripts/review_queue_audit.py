"""Measure the private review queue on the fixed FL cohort. Freeze choices before opening grading files."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations, product
from math import prod
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import compare_grades, review_audit, review_queue, trajectory_cost
from triage import grading, grading_feedback, holmes_io

_SNAPSHOT = "b0e7c6f726bcccaa45773d94fea647fdd60d01d8"
_MANIFEST = "11dbdd06591097894e52e571b8e32f672769d7742d5e92dcd68a0aa1e9b857be"


def _require(ok):
    if not ok:
        raise ValueError("inconsistent learning cohort")


def _counts(names, screens, labels):
    passed = [n for n in names if labels[n]["passed"]]
    tokens = sum(screens[n]["total_tokens"] for n in names)
    passed_tokens = sum(screens[n]["total_tokens"] for n in passed)
    return {
        "questions": len({n.split("-")[0] for n in names}),
        "runs": len(names),
        "passed": len(passed),
        "failed": len(names) - len(passed),
        "total_tokens": tokens,
        "passed_tokens": passed_tokens,
        "failed_tokens": tokens - passed_tokens,
    }


def _matched(questions, priority, screens, labels):
    """Each question keeps its selected count. Include the original selection and every exact tie."""
    pools = []
    for members in questions.values():
        k = sum(screens[n]["priority"] for n in members)
        pools.append(list(combinations(members, k)))
    plans = prod(map(len, pools))
    # The fixed 8 x 3 pool has at most 6,561 alternatives.
    _require(plans <= 3**8)
    by_failures = Counter()
    within = at_least = both = 0
    for selection in product(*pools):
        cost = hits = 0
        for subset in selection:
            for n in subset:
                cost += screens[n]["total_tokens"]
                hits += not labels[n]["passed"]
        by_failures[hits] += 1
        within += cost <= priority["total_tokens"]
        at_least += hits >= priority["failed"]
        both += cost <= priority["total_tokens"] and hits >= priority["failed"]
    _require(both >= 1 and plans == sum(by_failures.values()))
    return {
        "plans": plans,
        "by_failures": {str(k): v for k, v in sorted(by_failures.items())},
        "within_tokens": within,
        "at_least": at_least,
        "both": both,
    }


def summarize(screens, labels):
    """Compare triage decisions with an independent label table. Unknown costs never become zero."""
    _require(
        isinstance(screens, dict) and isinstance(labels, dict) and screens and screens.keys() == labels.keys()
    )
    questions, groups = defaultdict(list), defaultdict(list)
    for name, screen in screens.items():
        match = isinstance(name, str) and re.fullmatch(r"(FL[0-9]{2})-r[123]\.json", name)
        _require(
            match
            and isinstance(screen, dict)
            and isinstance(screen.get("group"), str)
            and screen["group"] in review_queue._GROUPS
            and screen.get("priority") is (screen["group"] in ("syntax", "tools"))
            and holmes_io.valid_counter(screen.get("total_tokens"))
            and isinstance(labels[name], dict)
            and type(labels[name].get("passed")) is bool
        )
        questions[match[1]].append(name)
        groups[screen["group"]].append(name)
    _require(all(len(members) == 3 for members in questions.values()))
    selected = {n for n, r in screens.items() if r["priority"]}
    priority = _counts(selected, screens, labels)
    return {
        "all": _counts(screens, screens, labels),
        "priority": priority,
        "rest": _counts(screens.keys() - selected, screens, labels),
        "groups": {g: _counts(names, screens, labels) for g, names in sorted(groups.items())},
        "matched": _matched(questions, priority, screens, labels),
    }


def _freeze(files):
    screens, digests = {}, {}
    for path in files:
        payload = holmes_io.read_payload(path)
        raw = holmes_io.parse_object(payload)
        decision = review_queue.freeze(raw)
        _require(decision["group"] != "feedback")
        usage, _ = trajectory_cost.audit(raw)
        screens[path.name] = {k: decision[k] for k in ("group", "priority")} | {
            "total_tokens": usage["total_tokens"]
        }
        digests[path.name] = sha256(payload).hexdigest()
    return screens, digests


def _snapshot(fingerprints, names):
    expected = set(names) | {"runs.jsonl", "blind_key.json", "grades_final.json"}
    _require(fingerprints.keys() == expected)
    payload = json.dumps(fingerprints, sort_keys=True, separators=(",", ":")).encode()
    _require(sha256(payload).hexdigest() == _MANIFEST)
    return {"commit": _SNAPSHOT, "files": len(fingerprints), "manifest_sha256": _MANIFEST}


def checked_grades(screens, digests, *, verify_snapshot):
    """Join the original FL labels only after the caller has frozen every run."""
    expected = trajectory_cost.FILES
    _require(screens.keys() == digests.keys() == set(expected))
    fingerprints = dict(digests)
    binding = {"fingerprints": fingerprints} if verify_snapshot else {}
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json", **binding)
    labels = review_audit.match(list(grades.values()), key, expected)
    _require(grading_feedback.groups(key).keys() == {grading_feedback.NONE})
    (batch,) = compare_grades.checked_batches(key, **binding).values()
    snapshot = {"snapshot": _snapshot(fingerprints, expected)} if verify_snapshot else {}
    _require(batch.tokens.keys() == batch.rows.keys() == key.keys())
    checked = 0
    for code, link in key.items():
        name = f"{grading.question(code)}-r{link['repeat']}.json"
        tokens = batch.tokens[code]
        _require(holmes_io.valid_counter(tokens) and tokens == screens[name]["total_tokens"])
        if "answer_sha256" in link:
            _require(digests[name] == link["answer_sha256"])
            checked += 1
    return labels, {"source_digests_checked": checked, "usage_checked": len(expected), **snapshot}


def collect(*, verify_snapshot=False):
    expected = trajectory_cost.FILES
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(expected and tuple(p.name for p in files) == expected and len(set(expected)) == len(files))
    screens, digests = _freeze(files)
    labels, checks = checked_grades(screens, digests, verify_snapshot=verify_snapshot)
    return {"version": 1, **checks, **summarize(screens, labels)}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument(
        "--verify-snapshot", action="store_true", help="require all 27 files from the original grading commit"
    )
    args = cli.parse_args(argv)
    try:
        report = collect(verify_snapshot=True) if args.verify_snapshot else collect()
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        RecursionError,
        OverflowError,
        OSError,
    ):
        cli.error("cannot verify the learning cohort, queue decisions or usage")
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
