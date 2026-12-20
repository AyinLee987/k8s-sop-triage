"""Replay only the frozen, known FL cohort. No free text or machine identities in the output."""

from __future__ import annotations

import json
import sys
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    claim_scope_audit,
    compare_grades,
    review_audit,
    review_queue_audit,
    trajectory_cost,
)
from triage import cfs_citations, holmes_io, trajectory


def freeze(raw):
    trace = trajectory.review(raw)
    seen = cfs_citations.inspect(raw, trace)
    roots = []
    if trace["state"] in ("review", "no_flags"):
        for i, root in enumerate(trajectory.parse_report(raw)["root_causes"]):
            selected = [r for r in seen if r["root"] == i]
            roots.append(
                {
                    "services": trajectory.services(root["object"]),
                    "secondary": root.get("role") == "secondary",
                    "cpu": root.get("mechanism") == "cpu",
                    "sidecar_check": any(
                        f["claim"] == f"root_causes.{i}" and f["code"] == "pod_container_scope"
                        for f in trace["findings"]
                    ),
                    "paired_text": any(r["alternatives"] for r in selected),
                    "counter_match": bool(selected),
                }
            )
    return {"total_tokens": raw["total_tokens"], "roots": roots, "citations": seen}


def run():
    frozen, digests = {}, {}
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        body = holmes_io.read_payload(path)
        frozen[path.name] = freeze(holmes_io.parse_object(body))
        digests[path.name] = sha256(body).hexdigest()
    _, audit = review_queue_audit.checked_grades(frozen, digests, verify_snapshot=True)
    # Use the same in-memory grade objects for the second manifest check and the service join.
    fingerprints = digests.copy()
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json", fingerprints=fingerprints)
    compare_grades.checked_batches(key, fingerprints=fingerprints)
    review_queue_audit._snapshot(fingerprints, trajectory_cost.FILES)
    all_roots = []
    for row in grades.values():
        name = key[row["run"]]["answer_file"].split("/")[-1]
        roots = frozen[name]["roots"]
        extras = claim_scope_audit._services(row["extra"], roots)
        for r in roots:
            all_roots.append({**r, "match_extra": len(r["services"]) == 1 and r["services"][0] in extras})
    views = {}
    for flag in ("secondary", "cpu", "sidecar_check", "counter_match", "paired_text"):
        selected = [r for r in all_roots if r[flag]]
        views[flag] = {
            "selected": len(selected),
            "same_name_as_extra": sum(r["match_extra"] for r in selected),
        }
    return {
        "checked": audit["snapshot"]["files"],
        "investigations": len(frozen),
        "roots": len(all_roots),
        "views": views,
        "citations": {name[:-5]: r["citations"] for name, r in frozen.items() if r["citations"]},
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
