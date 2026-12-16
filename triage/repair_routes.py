"""Opt-in, same-poll route evidence separate from the repair prompt and decisions."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from triage import remediate, route_prompt, route_snapshot

_VERSION = 1


def _digest(scenario, mode, key, stats, snapshot):
    # This detects mismatched copies, not a rewritten archive or a false source.
    payload = ["repair_routes", _VERSION, scenario, mode, key, stats, snapshot]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


@dataclass
class Recorder:
    scenario: str
    mode: str
    polls: dict = field(default_factory=dict, init=False, repr=False)

    def bundle(self):
        """Link this recorder to the top-level result only. Never put a table in the history."""
        return {"version": _VERSION, "polls": self.polls}

    def add(self, key, stats, snapshot):
        if key in self.polls:
            raise ValueError("repeated repair poll")
        self.polls[key] = {
            "snapshot": snapshot,
            "sha256": _digest(self.scenario, self.mode, key, stats, snapshot),
        }


def observe(lc, since, recorder, key, **options):
    """Reuse the normal observation and its optional callback without a second read."""
    if recorder is None:
        return remediate.observe(lc, since, **options)
    stats, _, snapshot = route_prompt.observe(lc, since, **options)
    recorder.add(key, stats, snapshot)
    return stats


def table(entry, *, scenario, mode, key, stats):
    """A missing snapshot is distinct from an absent, incompatible or swapped receipt."""
    if type(entry) is not dict or entry.keys() != {"snapshot", "sha256"}:
        raise ValueError("invalid repair poll receipt")
    snapshot = entry["snapshot"]
    if entry["sha256"] != _digest(scenario, mode, key, stats, snapshot) or (
        snapshot is not None and not route_snapshot.validate(stats, snapshot)
    ):
        raise ValueError("mismatched repair poll receipt")
    return snapshot
