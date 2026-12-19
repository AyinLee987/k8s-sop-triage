"""Read-only comparison at the actual issue positions. Do not print any parameters or replies."""

from __future__ import annotations

import json
from collections import Counter

from scripts import redecision
from triage import (
    decision_drift,
    drift_repair,
    drift_revision,
    holmes_io,
    revision_projection,
)
from triage.redecision import require


def _audit(prefix, n, first):
    opt = {"issued": n, "compacted": False}
    jq = drift_repair.preview_revision_query(prefix, **opt)
    table = drift_repair.preview_revision_table(prefix, **opt)
    total = Counter(origins=1, first=int(first), jq_candidates=int(jq.params is not None))
    if table.replacement is None:
        total["held"] += 1
        return total
    checked = drift_revision.compare(prefix, **opt, replacement=table.replacement)
    require(checked.get("column_edit") == "escape_revision" and checked["position"] == table.position)
    require(checked["before"] == ["metadata_path"] and not checked["after"])
    require(not checked["changes"] and not checked["peers_changed"] and not checked["tool_changed"])
    original = prefix[-1]["tool_calls"][table.position - 1]["function"]
    before = holmes_io.parse_object(original["arguments"])
    cols = before["columns"].split(",")
    alias, sep, path = cols[table.column - 1].partition(":")
    require(sep and path == revision_projection._REV)
    cols[table.column - 1] = alias + ":" + revision_projection.ESCAPED_REV
    after = holmes_io.parse_object(table.replacement["arguments"])
    require(holmes_io._same_json(after, {**before, "columns": ",".join(cols)}))
    filtered = bool(before.get("filter_pattern"))
    require(checked["confirm"] == (["row_filter"] if filtered else []))
    total.update(
        table_candidates=1,
        first_table=int(first),
        filter_review=int(filtered),
        both=int(jq.params is not None),
    )
    # A different header preserves the field set but not the proposed one-column fix.
    cols[table.column - 1] = "changed_" + cols[table.column - 1]
    damaged = {**table.replacement, "arguments": json.dumps({**after, "columns": ",".join(cols)})}
    require("column_edit" not in drift_revision.compare(prefix, **opt, replacement=damaged))
    total["alias_rejected"] += 1
    return total


def collect():
    totals = Counter()
    for _, history, _ in redecision.histories():
        full = decision_drift.locate(history, compacted=False)
        require(full and full["last"] == "answer")
        first = {v["issued"] for v in decision_drift.first_verified(full)}
        totals["runs"] += 1
        for i, msg in enumerate(history):
            if not msg.get("tool_calls"):
                continue
            prefix = history[: i + 1]
            step = decision_drift.pending(prefix, compacted=False)
            require(step)
            totals["batches"] += 1
            for row in step.get("metadata_checks", ()):
                n = row["issued"]
                totals.update(_audit(prefix, n, n in first))
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify the release edit comparison.") from None
