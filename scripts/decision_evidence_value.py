"""Count distinct investigations and redundant prompts in the stopped-answer checklist.

Only the frozen learning set. This is retrospective coverage of existing
outcomes, not a correction rate, a cost saving, or a model intervention.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_coverage, review_queue_audit, trajectory_cost
from triage import decision_previews, grading_feedback, holmes_io

_require = dispatch_coverage._require
_BASE = ("tool", "answer")
# Keep the original six questions fixed even if the host later adds other checks.
_BUSINESS = (
    "sample_check",
    "payment_check",
    "interval_check",
    "catalog_check",
    "checkout_check",
    "probe_check",
)


def _freeze(record):
    _require(set(_BUSINESS) <= set(decision_previews.EVIDENCE_FIELDS))
    _require(not grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    messages = holmes_io.evidence_history(record)
    _require(messages and holmes_io.terminal_problem(record, record.get("result")) is None)
    note = decision_previews.inspect(messages, prompt=record.get("prompt"), scope="fields", evidence=True)
    _require(note and note["last"] == "answer")
    usage, _ = trajectory_cost.audit(record)
    _require(note["turns"] == usage["llm_calls"])
    for key in _BUSINESS:
        if note.get(key):
            _require(note[key]["turn"] == note["turns"])
    return {
        "flags": {key: bool(note.get(key)) for key in _BASE + _BUSINESS},
        "other_context": bool(
            note.get("scope_location") or note.get("monitor_check") or note["wording_hint_only"]
        ),
        "turns": note["turns"],
        "total_tokens": usage["total_tokens"],
    }


def summarize(rows, labels):
    """Per-signal overlap and all matched additions, keeping the original selections fixed."""
    _require(rows and rows.keys() == labels.keys())
    questions = defaultdict(list)
    hits = {key: set() for key in _BASE + _BUSINESS}
    extra_context = set()
    for name, row in rows.items():
        match = re.fullmatch(r"(FL[0-9]{2})-r[123]\.json", name)
        _require(match and type(labels[name]["passed"]) is bool)
        _require(holmes_io.valid_counter(row["total_tokens"]))
        _require(holmes_io.valid_counter(row["turns"]) and row["turns"] > 0)
        _require(type(row["other_context"]) is bool and row["flags"].keys() == hits.keys())
        questions[match[1]].append(name)
        if row["other_context"]:
            extra_context.add(name)
        for key, present in row["flags"].items():
            _require(type(present) is bool)
            if present:
                hits[key].add(name)
    _require(len(questions) <= 8 and all(len(group) == 3 for group in questions.values()))
    counts = Counter(n for names in hits.values() for n in names)
    existing = set().union(*(hits[k] for k in _BASE))
    business = set().union(*(hits[k] for k in _BUSINESS))
    combined = existing | business
    added = business - existing

    def count(names):
        raw = review_queue_audit._counts(names, rows, labels)
        return {k: raw[k] for k in ("questions", "runs", "failed", "passed")}

    groups = {
        "all": set(rows),
        "default": existing,
        "business": business,
        "already_selected": business & existing,
        "added": added,
        "combined": combined,
        "quiet": set(rows) - combined,
        "context_only": extra_context - combined,
    }
    profiles = {
        key: {
            "all": count(names),
            "outside_default": count(names - existing),
            "only_signal": count({n for n in names if counts[n] == 1}),
        }
        for key, names in hits.items()
    }
    remaining = {q: [n for n in group if n not in existing] for q, group in questions.items()}
    pool = {n: {"priority": n in added, "total_tokens": rows[n]["total_tokens"]} for n in set(rows) - existing}
    costs = review_queue_audit._counts(added, rows, labels)
    matched = review_queue_audit._matched(remaining, costs, pool, labels)
    # Counts are by review category, not individual receipts or evidence lines.
    return {
        "decisions": sum(row["turns"] for row in rows.values()),
        "counts": {k: count(v) for k, v in groups.items()},
        "profiles": profiles,
        "categories": sum(counts.values()),
        "by_categories": {
            str(i): count({n for n in rows if counts[n] == i}) for i in sorted({counts[n] for n in rows})
        },
        "fixed_default_additions": matched,
    }


def collect():
    rows, labels, checks = dispatch_coverage._checked(_freeze)
    return {"version": 1, "sent": 0, **checks, **summarize(rows, labels)}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never show a history, answer or grade
        raise SystemExit("Could not check the frozen evidence cohort.") from None
