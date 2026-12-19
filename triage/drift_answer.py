"""Bounded reader status at the verified submission boundary. No text or suggested edits."""

from __future__ import annotations

from triage import decision_format, decision_route_counts

_MAX_CHARS = 131072
_FIELDS = ("final", "framing", "batch", "readable", "scope_supported", "v4_filter")


def _format(message, step):
    if len(message["content"]) > _MAX_CHARS:
        return {"state": "not_checked", "reason": "length"}
    status = decision_format.inspect(message)
    if status is None:
        return {"state": "not_checked", "reason": "unsupported"}
    summary = {"state": "checked", **{key: status[key] for key in _FIELDS}}
    issue = step.get("terminal")
    if issue and issue["kind"] == "unreadable_report" and issue["locations"]:
        # Candidate punctuation sites may have multiple legitimate interpretations.
        summary["punctuation"] = {
            "locations": issue["locations"][:12],
            "count": len(issue["locations"]),
            "ambiguous": bool(issue["ambiguous_pairs"]),
        }
    return summary


def _checks(history, step):
    """Only called after validating the entire uncompressed answer prefix."""
    message = {k: v for k, v in history[-1].items() if k != "token_count"}
    summary = _format(message, step)
    routes = {"state": "not_checked", "reason": "format"}
    if summary.get("scope_supported"):
        routes = decision_route_counts._review(history[:-1], message)
    return {"format": summary, "routes": routes}
