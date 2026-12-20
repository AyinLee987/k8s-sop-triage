"""Replay the fixed 24 learning records as single private reviews. Never log raw pages or bodies."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision, trajectory_cost, trajectory_review
from triage import holmes_io, incident_latency, review_notes, trajectory, wording
from triage.redecision import require

# Single local pages at 1da0df08 in the pinned cohort order, replacing each random ticket with TICKET.
BASELINE = "0d645a02a0b0f6634d86cd2cd2d5d48d9a3fbf3566ea363fa322f9df35a9408c"


def replay():
    baseline = hashlib.sha256()
    count = 0
    locations = []
    with TemporaryDirectory(prefix="incident-latency-") as tmp:
        for name, raw in redecision._records():
            count += 1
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
    return {"reports": count, "matching_original_after_removing_note": count, "locations": locations}


if __name__ == "__main__":
    print(json.dumps(replay(), ensure_ascii=False, indent=2))
