"""Provisional string matching. An unavailable rule is never a negative diagnosis label."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

MATCH = "matched"
MISS = "unmatched"
MISSING = "missing_rules"
UNKNOWN = "unverified"


@dataclass(frozen=True)
class Cause:
    name: str
    reasons: tuple[str, ...]
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Rules:
    causes: tuple[Cause, ...]
    decoys: tuple[str, ...]


def _require(ok):
    if not ok:
        raise ValueError("invalid keyword screen definition")


def _words(items):
    _require(isinstance(items, list) and all(isinstance(item, str) and item.strip() for item in items))
    return tuple(items)


def freeze(expected):
    """Validate the inputs used by screening, without keeping a mutable reference to the answer key."""
    _require(isinstance(expected, dict))
    rest = expected.get("also", [])
    _require(isinstance(rest, list))
    causes = []
    for item in [expected, *rest]:
        _require(isinstance(item, dict))
        target = item.get("object")
        _require(target is None or isinstance(target, dict))
        name = (target or {}).get("name", "")
        _require(isinstance(name, str))
        reasons = _words(item.get("accept_cause_keywords", []))
        evidence = _words(item.get("key_evidence", []))
        causes.append(Cause(name, reasons, evidence))
    decoys = expected.get("not_cause")
    if decoys is None:
        decoys = []
    _require(isinstance(decoys, list) and all(isinstance(entry, dict) for entry in decoys))
    return Rules(tuple(causes), _words([entry.get("name") for entry in decoys]))


def screen(answer, expected, noise_keywords):
    rules = expected if isinstance(expected, Rules) else freeze(expected)
    text = answer.lower()
    parts = []
    for cause in rules.causes:
        cause_hits = [k for k in cause.reasons if k.lower() in text]
        evidence_hits = [k for k in cause.evidence if k.lower() in text]
        parts.append(
            {
                "object": cause.name,
                "object_mentioned": bool(cause.name) and cause.name.lower() in text,
                "cause_hits": cause_hits,
                "evidence_hits": evidence_hits,
                "ok": bool(cause_hits and evidence_hits) if cause.reasons and cause.evidence else None,
            }
        )
    # Every cause needs both rules, even if a different cause failed to match.
    eligible = all(p["ok"] is not None for p in parts)
    matched = all(p["ok"] for p in parts) if eligible else None
    result = {
        "object_mentioned": parts[0]["object_mentioned"],
        "cause_hits": parts[0]["cause_hits"],
        "evidence_hits": parts[0]["evidence_hits"],
        "keyword_status": (MATCH if matched else MISS) if eligible else MISSING,
        "auto_correct": matched,
        "noise_named": [word for word in noise_keywords if word.lower() in text],
    }
    if len(parts) > 1:
        result["root_causes"] = parts
    if rules.decoys:
        # A mention is not evidence of blame.
        result["decoy_named"] = [name for name in rules.decoys if name.lower() in text]
    return result


def status(row):
    """Historical booleans did not distinguish missing rules from negative matches."""
    grade = row.get("grade")
    if isinstance(grade, dict) and "auto_correct" in grade:
        state, value = grade.get("keyword_status"), grade["auto_correct"]
        if (state == MATCH and value is True) or (state == MISS and value is False):
            return state
        if state == MISSING and value is None:
            return MISSING
    return UNKNOWN


def progress(row):
    if row.get("error"):
        return "ERROR"
    return {
        MATCH: "keyword match",
        MISS: "no keyword match",
        MISSING: "needs grading (missing keyword rules)",
        UNKNOWN: "needs grading (unverified keyword rules)",
    }[status(row)]


def counts(completed):
    states = Counter(status(row) for row in completed)
    eligible = states[MATCH] + states[MISS]
    ratio = f"{states[MATCH]}/{eligible}" if eligible else "n/a"
    return ratio, states[MISSING], states[UNKNOWN]
