"""Opt-in, same-poll route evidence separate from the repair prompt and decisions."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from triage import (
    holmes_io,
    remediate,
    repair_evidence,
    repair_plan,
    route_mix,
    route_prompt,
    route_snapshot,
    traffic_scope,
)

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


def _require(condition):
    if not condition:
        raise ValueError("inconsistent repair route evidence")


def _measurements(trial):
    """Follow reads, not dictionary order. The first poll is renamed only on retry."""
    if "observation_first" in trial:
        yield "first", "superseded", trial["observation_first"]
    if trial["observation"] is not None:
        phase = "retest" if "observation_first" in trial else "first"
        yield phase, "retained" if trial["kept"] else "discarded", trial["observation"]
    if "after_rollback" in trial:
        yield "rollback", "rollback", trial["after_rollback"]


def _review(record):
    repair_plan.check(record)
    mode, scenario = record["verification"], record["scenario"]
    initial, rounds = record["before"], record["rounds"]
    _require(
        mode in ("batch", "per_action")
        and type(scenario) is str
        and scenario.strip()
        and type(rounds) is list
        and not holmes_io.outcome_problem(record)
        and remediate.reliable_observation(initial)
        and initial.get("observation_revision") == traffic_scope.OBSERVATION_REVISION
    )
    receipts = None
    if "repair_routes" in record:
        bundle = record["repair_routes"]
        _require(
            type(bundle) is dict
            and bundle.keys() == {"version", "polls"}
            and type(bundle["version"]) is int
            and bundle["version"] == _VERSION
            and type(bundle["polls"]) is dict
        )
        receipts = bundle["polls"]

    polls, trials = {}, []

    def read(key, stats):
        _require(key not in polls and stats.get("seconds_basis") == initial.get("seconds_basis"))
        snapshot = None
        if receipts is not None:
            _require(stats.get("seconds_basis") == traffic_scope.POLL_WAIT)
            snapshot = table(receipts[key], scenario=scenario, mode=mode, key=key, stats=stats)
        polls[key] = "checked" if snapshot is not None else "unavailable"
        return snapshot

    cursor = "initial"
    current, routes = initial, read(cursor, initial)
    for i, rnd in enumerate(rounds, 1):
        _require(
            type(rnd["round"]) is int
            and rnd["round"] == i
            and not current["resolved"]
            and not holmes_io.outcome_problem(rnd)
        )
        if "trials" not in rnd:
            # Terminal empty plan or parse failure; check_outcome checks its complete shape.
            _require(i == len(rounds) and record["outcome"] in ("agent_stopped", "no_plan"))
            continue
        _, effective = repair_evidence.verified_round(rnd, current, mode)
        for j, trial in enumerate(rnd["trials"], 1):
            baseline = cursor
            readings = []
            for phase, role, stats in _measurements(trial):
                key = f"r{i}.t{j}.{phase}"
                snapshot = read(key, stats)
                comparison = route_mix.compare(current, stats, before_routes=routes, after_routes=snapshot)
                readings.append({"poll": key, "role": role, "comparison": comparison})
                if role in ("retained", "rollback"):
                    cursor, routes = key, snapshot
            trials.append(
                {
                    "round": i,
                    "trial": j,
                    "actions": list(trial["action_numbers"]),
                    "decision": trial["decision"],
                    "baseline": baseline,
                    "effective": cursor,
                    "measurements": readings,
                }
            )
            current = trial["effective_observation"]
        _require(holmes_io._same_json(current, effective))

    repair_evidence.check_outcome(record, current)
    if receipts is not None:
        _require(receipts.keys() == polls.keys())
    recovery = "not_recovered"
    if current["resolved"]:
        if cursor == "initial":
            recovery = "initial_observation"
        elif cursor.endswith(".rollback"):
            recovery = "after_rollback"
        else:
            recovery = "after_kept_trial"
    if "recovery_stage" in record:
        _require(recovery in ("initial_observation", "after_rollback") and recovery == record["recovery_stage"])
    return {
        "version": _VERSION,
        "evidence": "recorded" if receipts is not None else "aggregate_only",
        "outcome": record["outcome"],
        "recovery": recovery,
        "final": cursor,
        "polls": polls,
        "trials": trials,
    }


def review(record):
    """Return verified anonymous trial links only after checking the entire record."""
    try:
        return _review(record)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise ValueError("invalid repair route evidence") from None
