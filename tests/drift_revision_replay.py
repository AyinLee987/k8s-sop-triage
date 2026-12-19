"""Review the selected synthetic alternative in place, then verify private previews by prefix only."""

from __future__ import annotations

import json
from collections import Counter

import repair_handoff as task

from scripts import redecision
from triage import dispatch_draft, drift_repair, drift_revision
from triage.redecision import require


def synthetic():
    rows = {}
    for i, batch in enumerate(task.batches(), 1):
        original, _ = task._selected(batch, "KKK")
        for j, item in enumerate(batch, 1):
            for choice in "AB":
                kind, raw = item.options["KAB".index(choice)]
                replacement = {"name": task._TOOLS[kind], "arguments": raw}
                result = drift_revision.compare(original, compacted=False, issued=j, replacement=replacement)
                require(result["state"] != "invalid" and (result["issued"], result["position"]) == (j, j))
                rows[f"{i}.{j}-{choice}"] = {
                    "chosen_by_key": task.KEY[i - 1][j - 1] == choice,
                    "state": result["state"],
                    "after": result["after"],
                    "changes": [r["field"] for r in result.get("changes", [])],
                    "confirm": result.get("confirm", []),
                    "peer_delta": result["peers_changed"],
                }
    return rows


def _preview(h, row):
    check, position = row["check"], row["position"]
    if check == "confirm_window":
        draft = dispatch_draft.preview_open_log_end(h, position=position)
    elif check == "confirm_revision_query":
        proposal = drift_repair.preview_revision_query(h, compacted=False, issued=row["issued"])
        require(proposal.params and proposal.state == check)
        return {"name": proposal.summary()["tool"], "arguments": json.dumps(proposal.params)}
    elif check == "confirm_all_ports":
        draft = drift_repair.preview_all_service_ports(h, compacted=False, issued=row["issued"])
    elif check in ("quotes", "address"):
        draft = dispatch_draft.prepare(h, static_checks=True)
    else:
        return None
    require(draft.state == "ready" and draft.positions == (position,))
    return draft.message["tool_calls"][position - 1]["function"]


def audit():
    counts = Counter()
    for _, history, _ in redecision.histories():
        counts["runs"] += 1
        for i, msg in enumerate(history):
            if not msg.get("tool_calls"):
                continue
            h = history[: i + 1]
            report = drift_repair.inspect(h, compacted=False)
            require(report["state"] == "ready")
            counts["batches"] += 1
            for row in report["actions"]:
                current = msg["tool_calls"][row["position"] - 1]["function"]
                proposed = _preview(h, row)
                if proposed is None:
                    continue
                result = drift_revision.compare(
                    h, compacted=False, issued=row["issued"], replacement=proposed
                )
                check = row["check"]
                require(result["state"] == "compared")
                require(result.get("verified_edit") == ("drop_ip" if check == "address" else None))
                require(not result["changes"] and not result["peers_changed"])
                require(result["before"] == [row["kind"]] and not result["after"])
                expected = {
                    "confirm_window": ["end_time"],
                    "confirm_revision_query": ["tool"],
                    "confirm_all_ports": ["service_port"],
                    "address": [],
                }
                require(result["confirm"] == expected.get(check, []))
                counts[check] += 1
                if check == "quotes" and current["name"] == "fetch_pod_logs":
                    counts["log_quotes"] += 1
    require(counts["runs"] == 24 and counts["batches"] == 451)
    return counts


if __name__ == "__main__":
    try:
        print(json.dumps({"history": audit(), "synthetic": synthetic()}, sort_keys=True))
    except Exception:  # noqa: BLE001 - do not expose any investigation
        raise SystemExit("Unable to reconcile revisions.") from None
