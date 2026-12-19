"""Replay fixed decisions from the retained-export trial. No participant text is executed."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from scripts import log_budget_handoff as trial
from triage.log_preview import split_output
from triage.redecision import require

# Hand-checked decision coordinates only. Two authors received feedback,
# and only those two received the new ticket.
_CHOICES = {
    "choice": {"J7": (4, 100), "P4": (4, 100), "T9": (9, 85)},
    "review": {"J7": (4, 100), "P4": (4, 100), "T9": (9, 85)},
    "signal": {"J7": (9, 85), "P4": (9, 100)},
    "transfer": {"J7": (5, 93), "P4": (5, 93)},
}
_DIGEST = {
    "initial": "eabab9b143d988fcb6d2d7d7a3542bdb09dea55fa260f7bfccb0eb871c2428fd",
    "alternative": "59212b501f916b7aa58c52312af6f8d5a3276d3468c3f20b1ed893006cd6c606",
}


def _page(api, n, limit, other):
    key, three = trial._ORDER[n - 1]
    require(three and 0 < limit <= 100)
    snapshot = trial._make(key, "edge" if other and key == "f3n" else "base")
    first = json.loads(trial._read(api, key, snapshot, True)[0])
    wire, (_, available), shown = trial._read(api, key, snapshot, True, limit)
    data = json.loads(wire)
    require(data["params"] == dict(first["params"], limit=limit))
    body, _ = split_output(data["data"])
    rows = [json.loads(line) for line in body.splitlines()]
    ids = {r["http.req.id"] for r in rows}
    ordinary, candidates, _, expected, _ = trial._counts(snapshot)
    slow = sum(r["http.resp.took_ms"] >= 180 for r in rows)
    require(shown == available == len(ids) == len(rows) == candidates and slow == expected)
    return {
        "issued": n,
        "limit": limit,
        "shown": shown,
        "slow": slow,
        "required": ordinary // 20 + 1,
        "proves": 20 * slow > ordinary,
    }


def run(api):
    tickets = trial.run(api)
    for key, digest in _DIGEST.items():
        require(hashlib.sha256(tickets[key].encode()).hexdigest() == digest)
    out = {}
    for phase, choices in _CHOICES.items():
        other = phase == "transfer"
        target = 5 if other else 9
        out[phase] = {
            author: {**_page(api, n, limit, other), "priority": n == target}
            for author, (n, limit) in choices.items()
        }
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(trial.source.pinned._load(args.source)), sort_keys=True))
