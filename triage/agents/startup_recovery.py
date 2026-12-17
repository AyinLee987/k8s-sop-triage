"""Optional, single-judgment recovery using only current worker startup evidence."""

from __future__ import annotations

import json

from triage.agents import sop_steps, worker_startup

_COUNTS = {"desired": 1, "updated": 1, "ready": 0, "available": 0}
_FIELDS = {"status", "cause_category", "cause", "object", "evidence", "unknowns"}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("ambiguous judgment")
    return data


def _reason(text, canonical):
    # Check the original reply. A lenient parser can discard objects, extra
    # citations or duplicated keys that should disqualify automatic recovery.
    if not isinstance(text, str) or len(text) > 3000:
        return None
    try:
        data = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.keys() - _FIELDS or data.get("unknowns", []) != []:
        return None
    citations = data.get("evidence", [])
    if (
        data.get("status") == "root_cause_found"
        and data.get("cause_category") == "wrong_command"
        and data.get("object") == canonical.object
        and data.get("cause", "") in ("", canonical.cause)
        and citations in ([], canonical.evidence[:1], canonical.evidence[1:])
    ):
        return "missing_citation"
    if (
        data.get("status") == "no_fault_found"
        and data.get("cause_category") == "no_fault"
        and data.get("cause", "") in ("", "未发现故障")
        and data.get("object") in (None, {})
        and citations == []
    ):
        return "false_clear"
    return None


def _single_failure(abnormal, overview, ev):
    if len(abnormal) != 1 or len(abnormal[0].pods) != 1 or overview.get("omitted_fields"):
        return False
    rows = [w for w in overview["workloads"] if w.get("name") == "worker"]
    if len(rows) != 1 or rows[0].get("kind") != "Deployment":
        return False
    for row in (rows[0], ev["workload"]):
        if any(type(row.get(k)) is not int or row[k] != v for k, v in _COUNTS.items()):
            return False
    pods = [
        p
        for p in overview["pods"]
        if p.get("app") == "worker" or sop_steps.owner_workload(p) == ("Deployment", "worker")
    ]
    if pods != [ev["pod"]]:
        return False
    # Restrict recovery to a single, complete previous-log line. A terminal
    # executable error without previous logs stays on the ordinary review path.
    log = ev.get("previous_logs", {})
    if ev.get("log_gap") or log.get("omitted_earlier_lines") or len(log.get("lines", [])) != 1:
        return False
    events = ev.get("events", {}).get("events")
    return (
        not ev.get("event_window_full")
        and isinstance(events, list)
        and all(
            row.get("reason") == "BackOff"
            and row.get("message") == "Back-off restarting failed container worker"
            for row in events
        )
    )


def recover(text, checked, abnormal, overview, ev, namespace):
    """Return a fresh canonical diagnosis and an audit reason, or leave the rejection unchanged."""
    if checked.status != "undetermined" or not checked.evidence or len(abnormal) != 1:
        return None
    proof = worker_startup.evidence(abnormal[0], ev, namespace)
    if not proof or proof != checked.evidence or not _single_failure(abnormal, overview, ev):
        return None
    diagnosis = worker_startup.diagnosis(proof, namespace)
    reason = _reason(text, diagnosis)
    return (diagnosis, reason) if reason else None
