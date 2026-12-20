"""Replay the fixed 24 learning records as single private reviews. Never log raw pages or bodies."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision, trajectory_cost, trajectory_review
from triage import (
    decision_drift,
    decision_review,
    decision_text,
    holmes_io,
    incident_latency,
    review_notes,
    trajectory,
    wording,
)
from triage.redecision import require

# Single local pages at 1da0df08 in the pinned cohort order, replacing each random ticket with TICKET.
BASELINE = "0d645a02a0b0f6634d86cd2cd2d5d48d9a3fbf3566ea363fa322f9df35a9408c"


def _clock_controls(raw):
    """Move just the named second in the one original assertion, never the logs."""
    original = trajectory.parse_report(raw)["root_causes"][1]["explains"]
    (clock,) = re.findall(r"[0-9]{2}:[0-9]{2}:[0-9]{2}", original)
    require(raw["result"].count(original) == 1)
    rows = []
    for delta in (-1, 0, 1):
        value = (datetime.strptime(clock, "%H:%M:%S") + timedelta(seconds=delta)).strftime("%H:%M:%S")
        text = raw["result"].replace(original, original.replace(clock, value))
        history = [*raw["messages"][:-1], {**raw["messages"][-1], "content": text}]
        record = {**raw, "result": text, "messages": history}
        if raw.get("unprocessed_result") == raw["result"]:
            record["unprocessed_result"] = text
        step = decision_drift.pending(history, compacted=False)
        require(step is not None and step["turn"] == 27)
        preview = decision_text.preview(
            history[:-1], decision_review._unsigned_message(history[-1]), prompt=raw["prompt"]
        )
        trace = trajectory.review(record)
        notes = review_notes.collect(record, trace)
        draft = wording.plan(record, trace, notes["series"], notes["coverage"], None)
        require(notes["scope"]["measurement"]["slow"] == 12)
        checks = {
            "event": any(e["kind"] == "scope_conflict" for e in step["events"]),
            "preview": bool(preview),
            "location": bool(notes["scope"]["separate"]),
            "wording": bool(draft and any(e["code"] == "latency_contribution" for e in draft["edits"])),
        }
        require(all(v == (delta == 0) for v in checks.values()))
        rows.append({"shift_seconds": delta, **checks})
    return rows


def replay():
    baseline = hashlib.sha256()
    count = 0
    locations = []
    controls = []
    with TemporaryDirectory(prefix="incident-latency-") as tmp:
        for name, raw in redecision._records():
            count += 1
            if name == "FL10-r3":
                controls = _clock_controls(raw)
            src = trajectory_cost.DEFAULT / (name + ".json")
            out = Path(tmp) / name
            trajectory_review.prepare(src, out)
            local = out / "local"
            index = holmes_io.read_response(local / "index.json")
            (ticket,) = index
            require(index[ticket]["record_digest"] == trajectory_review.digest(raw))
            page = (local / "overview.md").read_text(encoding="utf8").replace(ticket, "TICKET")
            trace = trajectory.review(raw)
            notes = review_notes.collect(raw, trace)
            draft = wording.plan(raw, trace, notes["series"], notes["coverage"], None)
            note = incident_latency.inspect(raw, trace, draft)
            if note:
                addition = incident_latency.markdown(note) + "\n\n"
                require(page.count(addition) == 1)
                page = page.replace(addition, "")
                locations.append({"case": name, **note})
            require("### 复核次因对延迟的贡献" not in page)
            baseline.update(page.encode("utf8"))
    require(count == 24 and baseline.hexdigest() == BASELINE)
    require(len(controls) == 3)
    return {
        "reports": count,
        "matching_original_after_removing_note": count,
        "locations": locations,
        "clock_controls": controls,
    }


if __name__ == "__main__":
    print(json.dumps(replay(), ensure_ascii=False, indent=2))
