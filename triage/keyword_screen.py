"""Provisional string matching. An unavailable rule is never a negative diagnosis label."""

from __future__ import annotations

from collections import Counter

MATCH = "matched"
MISS = "unmatched"
MISSING = "missing_rules"
UNKNOWN = "unverified"


def screen(answer, expected, noise_keywords):
    text = answer.lower()
    parts = []
    for cause in [expected, *expected.get("also", [])]:
        name = (cause.get("object") or {}).get("name", "")
        reasons = cause.get("accept_cause_keywords", [])
        evidence = cause.get("key_evidence", [])
        cause_hits = [k for k in reasons if k.lower() in text]
        evidence_hits = [k for k in evidence if k.lower() in text]
        parts.append(
            {
                "object": name,
                "object_mentioned": bool(name) and name.lower() in text,
                "cause_hits": cause_hits,
                "evidence_hits": evidence_hits,
                "ok": bool(cause_hits and evidence_hits) if reasons and evidence else None,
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
    if expected.get("not_cause"):
        # A mention is not evidence of blame.
        result["decoy_named"] = [d["name"] for d in expected["not_cause"] if d["name"].lower() in text]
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
