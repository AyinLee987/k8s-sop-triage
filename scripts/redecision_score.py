"""Make a local blind sheet or score it after a separate semantic judgment.

Keep the inputs and output directory private. Only give sheet.json to the
judge. The score command emits anonymous counts without answers or labels.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision as trial
from triage import feedback_pairs, holmes_io
from triage import redecision_grades as blind
from triage.redecision import require


def _collect(folder, manifest):
    require(manifest.keys() == {"binding", "receipts"})
    return trial.collect(folder, manifest["binding"], manifest["receipts"])


def prepare(folder, manifest, out):
    pairs = _collect(folder, manifest)
    sheet, key = blind.prepare(pairs, seed=secrets.randbits(128))
    out.mkdir(mode=0o700, exist_ok=False)
    trial._write(out / "key.json", key)
    trial._write(out / "sheet.json", sheet)
    return {"packet_id": sheet["packet_id"], "distinct_answers": len(sheet["answers"])}


def _attach_delivery(report, key, delivery):
    for row in report["pairs"]:
        by_arm = delivery[key["pairs"][row["pair"]]["prefix"]]
        require(by_arm.keys() == {"plain", "coached"})
        for arm, status in by_arm.items():
            require(status in ("delivered", "unavailable", "stopped"))
            row[arm]["receipt"] = status
    for arm, metrics in report["arms"].items():
        totals = Counter(delivered=0, unavailable=0, stopped=0)
        totals.update(p[arm]["receipt"] for p in report["pairs"])
        metrics["receipts"] = dict(totals)
    report["events"]["delivered"] = feedback_pairs.transitions(
        (
            p["question"],
            p["pair"],
            p["plain"]["receipt"] == "delivered",
            p["coached"]["receipt"] == "delivered",
        )
        for p in report["pairs"]
    )
    return report


def score(folder, manifest, out, grades):
    """Rebuild answers from all eight bound decisions before unblinding."""
    pairs = _collect(folder, manifest)
    saved = trial._read(out / "key.json")
    sheet, key = blind.prepare(pairs, seed=saved["seed"])
    require(holmes_io._same_json(key, saved))
    require(holmes_io._same_json(sheet, trial._read(out / "sheet.json")))
    result = blind.score(sheet, key, grades)
    _, plan = trial.load(folder, manifest["binding"])
    delivery = {}
    for ticket, row in plan.items():
        receipt = trial._read(folder / ticket / "receipt.json")
        require(trial.digest(receipt) == manifest["receipts"][ticket])
        delivery.setdefault(row["prefix"], {})[row["arm"]] = receipt["status"]
    return _attach_delivery(result, key, delivery)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--grades", type=Path)
    args = parser.parse_args()
    try:
        manifest = trial._read(args.manifest)
        if args.grades is None:
            result = prepare(args.folder, manifest, args.out)
        else:
            result = score(args.folder, manifest, args.out, trial._read(args.grades))
    except (
        KeyError,
        ValueError,
        TypeError,
        OSError,
        RecursionError,
        IndexError,
        OverflowError,
    ):
        parser.exit(2, "Could not verify the complete decision study.\n")
    # Isolated Python on Windows may encode redirected stdout as GBK.
    # Escaped JSON also round-trips through a UTF-8 reader in that case.
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
