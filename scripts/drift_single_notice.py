"""One interruption per investigation. Replay first notices on pinned learning histories only.

Drafts precede receipts from the same batch. All receipts from the previous
batch precede the next draft. Score the immutable first notice against the
earliest verified tool batch only after every policy has chosen.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_error_scope, redecision
from triage import decision_drift
from triage.redecision import require


@dataclass(frozen=True)
class Notice:
    turn: int
    issued: frozenset[int]
    phase: str


def _first(drafts, replies, *, wait=False):
    """At most one snapshot. A later arrival cannot repair an earlier notice."""
    turn = min((t for t, _ in drafts | replies), default=None)
    if turn is None:
        return None
    early = {n for t, n in drafts if t == turn}
    if early and not wait:
        return Notice(turn, frozenset(early), "draft")
    late = {n for t, n in replies if t == turn}
    return Notice(turn, frozenset(early | late), "reply")


def _positions(rows, terminal):
    result = set()
    for row in rows:
        t, i = row["turn"], row["issued"]
        require(type(i) is int and i > 0 and type(t) is int and 0 < t < terminal)
        result.add((t, i))
    return result


def freeze(drafts, metadata, errors, terminal):
    """Use only visible constraint locations and arrival batches, never final judgments."""
    require(type(terminal) is int and terminal >= 1)
    require(all(e["layer"] in ("client", "body") and e["visible_from"] == e["turn"] + 1 for e in errors))
    early = _positions(drafts, terminal)
    fields = _positions(metadata, terminal)
    receipts = _positions(errors, terminal)
    require(len(receipts) == len(errors))
    joint = early | fields | receipts
    require(len(joint) == len({i for _, i in joint}))
    outer = _positions([e for e in errors if e["layer"] == "client"], terminal)
    keep = _positions([e for e in errors if e["category"] != "denied"], terminal)
    return {
        "outer": _first(set(), outer),
        "errors": _first(set(), receipts),
        "draft": _first(early, set()),
        "metadata_errors": _first(fields, receipts),
        "metadata_skip_denied": _first(fields, keep),
        "combined": _first(early, receipts),
        "combined_skip_denied": _first(early, keep),
        "combined_wait": _first(early, receipts, wait=True),
    }


def _outcome(notice, target):
    if not target:
        return "outside" if notice else "outside_quiet"
    if not notice:
        return "silent"
    if notice.turn != target.turn:
        return "earlier" if notice.turn < target.turn else "later"
    if notice.issued == target.issued:
        return "exact"
    if notice.issued < target.issued:
        return "partial"
    return "different"


def score(notices, verified, metadata, terminal):
    targets = _positions([a for a in verified if a["issued"] is not None], terminal)
    target = _first(targets, set())
    fields = _positions(metadata, terminal)
    has_metadata = target is not None and any((target.turn, i) in fields for i in target.issued)
    totals = {"cohort": Counter(runs=1, with_target=int(target is not None), with_metadata=int(has_metadata))}
    for name, notice in notices.items():
        outcome = _outcome(notice, target)
        row = totals[name] = Counter([outcome])
        row["sent"] = int(notice is not None)
        row["before_dispatch"] = int(bool(notice and notice.phase == "draft"))
        row["exact_before_dispatch"] = int(outcome == "exact" and notice.phase == "draft")
        row["exact_without_metadata"] = int(outcome == "exact" and not has_metadata)
    for left, right in (
        ("errors", "metadata_errors"),
        ("metadata_errors", "metadata_skip_denied"),
        ("draft", "combined"),
        ("combined", "combined_skip_denied"),
        ("combined", "combined_wait"),
    ):
        if target:
            old, new = totals[left]["exact"], totals[right]["exact"]
            change = (("neither", "gained"), ("lost", "both"))[old][new]
            totals[left + "_to_" + right] = Counter([change])
    return totals


def run():
    totals = {}
    for _, history, archive in redecision.histories():
        # _reconcile checks all truncated public prefixes and binds replies
        # to the archived calls. Its body-error labels are retrospective.
        report, scope = drift_error_scope._reconcile(history, archive)
        terminal = scope["decisions"]
        drafts = [
            a
            for a in decision_drift.actions(report)
            if a["issued"] is not None and decision_drift.locally_checkable(a)
        ]
        metadata = scope.get("metadata_drafts", [])
        notices = freeze(drafts, metadata, scope["errors"], terminal)
        result = score(notices, decision_drift.verified_actions(report), metadata, terminal)
        for key, row in result.items():
            totals.setdefault(key, Counter()).update(row)
    cohort = totals["cohort"]
    require((cohort["runs"], cohort["with_target"]) == (24, 18))
    require((totals["outer"]["exact"], totals["errors"]["exact"]) == (5, 10))
    for key, row in totals.items():
        if key == "cohort":
            continue
        if "_to_" in key:
            require(row.total() == cohort["with_target"])
            continue
        for label in (
            "exact",
            "earlier",
            "later",
            "partial",
            "different",
            "silent",
            "outside",
            "outside_quiet",
        ):
            row.setdefault(label, 0)
        require(row["outside"] + row["outside_quiet"] == cohort["runs"] - cohort["with_target"])
        require(row["sent"] + row["silent"] + row["outside_quiet"] == cohort["runs"])
        require(
            sum(row[k] for k in ("exact", "earlier", "later", "partial", "different", "silent"))
            == cohort["with_target"]
        )
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - no details from private inputs
        raise SystemExit("First-notice comparison could not be verified.") from None
