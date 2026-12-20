"""Local investigation desk. Only the selected response is shown to the investigator."""

from __future__ import annotations

import argparse
import json
import random
from dataclasses import replace
from itertools import product
from pathlib import Path

from triage.holmes_io import parse_json

from . import cart_retry_probe as lab

READS = ("attempts", "headers", "dial")
TRIALS = ("client", "header", "both")
ALL = tuple(lab.Conditions(*flags) for flags in product((False, True), repeat=3))


def assignment():
    candidates = [c for c in ALL if c.disable or c.early or not c.once]
    rng = random.Random(1088)
    ids = rng.sample(range(1000, 10000), len(candidates))
    rng.shuffle(candidates)
    return dict(zip(ids, candidates, strict=True))


def change(original, action):
    if action not in TRIALS:
        raise ValueError("not a lab change")
    return replace(
        original,
        disable=original.disable and action == "header",
        early=original.early and action == "client",
    )


def display(action, sample):
    """Explicit allowlist. No case name, attempted change effect, trial label or hidden failure count."""
    obs = sample["Observed"]
    signals = sample["Signals"]
    if action == "open":
        return {
            "GET /cart": obs["HTTP"],
            "GetQuote_logical_spans": obs["Spans"],
            "policy_max_attempts": signals["PolicyMax"],
            "policy_retries_Unavailable": signals["RetriesUnavailable"],
        }
    if action == "attempts":
        return {"original_codes": obs["Attempts"]}
    if action == "headers":
        return {"original_response_events": signals["Responses"]}
    if action == "dial":
        return {"original_WithDisableRetry": signals["DisableOption"]}
    if action in TRIALS:
        return {"trial_codes": obs["Attempts"], "trial_HTTP": obs["HTTP"]}
    raise ValueError("unlisted action")


def ask(source: Path, directory: Path, ticket: int, action: str):
    """Admin-owned directory, one sequential investigator per ticket, never reuse a trial as the original."""
    original = assignment()[ticket]
    folder = directory / str(ticket)
    if action == "open":
        folder.mkdir()
        sample = lab.capture(source, original)
        with (folder / "original.json").open("x", encoding="utf-8") as f:
            json.dump(sample, f)
        step = 0
    else:
        if action not in READS + TRIALS:
            raise ValueError("unlisted action")
        step = next((i for i in range(5) if not (folder / f"{i}.json").exists()), None)
        if not step:
            raise ValueError("missing original request or exhausted budget")
        if action in TRIALS:
            sample = lab.capture(source, change(original, action))
        else:
            sample = parse_json((folder / "original.json").read_bytes())
            lab.validate(original, sample)
    receipt = {"step": step, "action": action, **display(action, sample)}
    with (folder / f"{step}.json").open("x", encoding="utf-8") as f:
        json.dump(receipt, f)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("ticket", type=int, choices=assignment())
    parser.add_argument("action", choices=("open", *READS, *TRIALS))
    args = parser.parse_args()
    print(json.dumps(ask(args.source, args.directory, args.ticket, args.action), separators=(",", ":")))
