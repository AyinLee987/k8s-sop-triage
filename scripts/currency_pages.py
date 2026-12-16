"""Output a blinded, typed projection of the complete visible source pages for two citations."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import currency_card
from triage import currency_pages


def collect():
    return currency_card._collect(currency_pages.project)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.parse_args()
    try:
        print(json.dumps(collect(), allow_nan=False, separators=(",", ":")))
    except (
        OSError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Cannot verify the review pages.\n")
