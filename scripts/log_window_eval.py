"""Run the local log-window audit on the 24 permitted FL learning records, or just import audit()."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from triage.log_window import audit
from triage.trajectory import _unique_fields

LEARN = ROOT / "results/holmes_batch/v4-learn-S0"
NAMES = tuple(f"FL{n:02d}-r{r}" for n in (2, 3, 4, 5, 6, 7, 9, 10) for r in (1, 2, 3))


def evaluate(details=False):
    counts, codes = Counter(), Counter()
    traces = {}
    for name in NAMES:
        path = LEARN / f"{name}.json"
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError("expected the fixed FL learning set")
        record = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
        result = audit(record)
        if result["state"] != "ok":
            raise ValueError("incomplete learning trace")
        counts.update(result["counts"])
        if result["findings"]:
            traces[name] = result["findings"]
            codes.update(f["code"] for f in result["findings"])
    summary = {
        "runs": len(NAMES),
        "flagged_runs": len(traces),
        "counts": dict(counts),
        "findings": dict(codes),
    }
    if details:
        summary["local_findings"] = traces
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", action="store_true", help="Include local FL names and call coordinates")
    args = parser.parse_args(argv)
    try:
        result = evaluate(args.details)
    except (ValueError, OSError, RuntimeError, RecursionError):
        parser.exit(2, "Audit incomplete. Check the 24 expected local learning records.\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
