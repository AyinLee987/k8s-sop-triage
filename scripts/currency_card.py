"""Export only selected time offsets and typed events after verifying all FL sources."""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_queue_audit, trajectory_cost
from triage import currency_card, holmes_io


def collect():
    return _collect(currency_card.card)


def _collect(project):
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in files) != trajectory_cost.FILES:
        raise ValueError("unexpected cohort")
    screens, digests, cards = {}, {}, []
    for path in files:
        payload = holmes_io.read_payload(path)
        raw = holmes_io.parse_object(payload)
        if data := project(raw):
            cards.append(data)
        usage, _ = trajectory_cost.audit(raw)
        screens[path.name] = {"total_tokens": usage["total_tokens"]}
        digests[path.name] = sha256(payload).hexdigest()
    # Freeze the projection first. Only the snapshot check needs the grade files.
    # Do not include the label, grade, source key or digest in the exported object.
    review_queue_audit.checked_grades(screens, digests, verify_snapshot=True)
    if len(cards) != 1:
        raise ValueError("expected one verified pair")
    return cards[0]


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.parse_args()
    try:
        print(json.dumps(collect(), allow_nan=False, indent=2))
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        RecursionError,
        OverflowError,
    ):
        cli.exit(2, "Cannot verify the currency review card.\n")


if __name__ == "__main__":
    main()
