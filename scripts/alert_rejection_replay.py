"""Check delivery on minimal chat envelopes made from fixed learning answers.

No alerts, external calls, files written or message output. This does not
reconstruct chat transport, costs or tool records from the CLI transcripts.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import alert_receiver as receiver
from scripts import redecision
from triage import decision_drift
from triage.redecision import require

# 00e514bf: SHA-256 of the ordered old receiver return values or fixed errors.
# Computed before changing the receiver, over the same verified input manifest.
_ORIGINAL = "292ca57907624f55f77113013acf1e50cc1bd70e296d414680678c929cd7a8ce"
_ERROR = "HolmesGPT: invalid final diagnosis"


def _project(text):
    """Exercise the receiver, keeping only the original fields for the comparison."""
    try:
        fields = receiver._diagnosis({"analysis": text}, {})
    except receiver._BadResponse as exc:
        require(receiver._failure(exc) == _ERROR and exc.rejection in receiver._REJECTIONS)
        return exc.rejection, {"error": _ERROR}
    require(fields.pop("tool_calls_provided") is False)
    return ("complete" if fields["answer"] is not None else "unstructured"), fields


def _line(name, original):
    row = json.dumps(
        [name, original], sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    return row.encode("utf-8") + b"\n"


def verify():
    digest = hashlib.sha256()
    by_action = {"located": Counter(), "unlocated": Counter()}
    statuses = Counter()
    for name, history, _ in redecision.histories():
        require(history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
        label, old = _project(history[-1]["content"])
        digest.update(_line(name, old))
        report = decision_drift.locate(history, compacted=False)
        require(report and report["last"] == "answer")
        found = decision_drift.first_verified(report)
        by_action["located" if found else "unlocated"][label] += 1
        statuses[label] += 1
    require(digest.hexdigest() == _ORIGINAL)
    require(statuses == Counter(complete=20, malformed=2, nonfinal=2))
    require(by_action["unlocated"] == Counter(complete=4, malformed=2))
    return {"legacy_output_matches": True, "diagnosis": statuses, "first_verified": by_action}


if __name__ == "__main__":
    try:
        print(json.dumps(verify(), sort_keys=True))
    except Exception:  # noqa: BLE001 - no text or upstream error material on the console
        sys.exit("Could not verify the frozen delivery comparison.")
