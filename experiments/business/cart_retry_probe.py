"""Run a single isolated /cart request per selected retry condition."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from . import cart_attempt_signals, catalog_path

_TEST = "TestCartRetryProbe"


@dataclass(frozen=True)
class Conditions:
    once: bool
    disable: bool
    early: bool

    def __post_init__(self):
        if any(type(flag) is not bool for flag in (self.once, self.disable, self.early)):
            raise ValueError("expected three boolean controls")

    @property
    def case(self):
        if self.disable:
            return "both" if self.early else "disabled"
        return "committed" if self.early else "open"

    @property
    def selection(self):
        return ("once." if self.once else "three.") + self.case


def validate(trial: Conditions, sample):
    if trial.disable or trial.early:
        expected = ["Unavailable"]
    elif trial.once:
        expected = ["Unavailable", "OK"]
    else:
        expected = ["Unavailable"] * 3
    cart_attempt_signals.check_sample(sample, "unary", trial.case, expected)


def capture(source: Path, trial: Conditions):
    """Private observation. Never pass the selection or full record to the investigator."""
    with catalog_path._run_fixture(source, _TEST, retry_probe=trial.selection) as (_, proc):
        sample = catalog_path._read_result(proc, _TEST, "CART_RETRY_PROBE ")
    validate(trial, sample)
    return sample


def run(source, repeats):
    if type(repeats) is not int or not 1 <= repeats <= 10:
        raise ValueError("invalid repeat count")
    panel = {}
    for _ in range(repeats):
        for flags in product((False, True), repeat=3):
            trial = Conditions(*flags)
            obs = capture(source, trial)["Observed"]
            counts = {"attempts": len(obs["Attempts"]), "http": obs["HTTP"]}
            if panel.setdefault(trial.selection, counts) != counts:
                raise ValueError("inconsistent outcomes across repeats")
    return {"repeats": repeats, "conditions": panel}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=2)
    opts = parser.parse_args()
    print(json.dumps(run(opts.source, opts.repeats), sort_keys=True))
