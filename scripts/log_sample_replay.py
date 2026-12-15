"""Evaluate fixed log follow-up policies on paired synthetic samples, without a cluster or model."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.log_sample import evaluate, report, worlds
from scripts import log_window_repro as pinned


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    load = parser.add_mutually_exclusive_group(required=True)
    load.add_argument("--source", type=Path, help="Local root containing the pinned upstream sources")
    load.add_argument("--installed", action="store_true", help="Check the installed Holmes package")
    parser.add_argument("--stress", choices=("development", "replication"), help="Paired high-volume replay")
    parser.add_argument("--original-stress", action="store_true", help="Replay the original public-summary pairs")
    parser.add_argument("--out", required=True, type=Path, help="New report directory")
    args = parser.parse_args(argv)
    if args.original_stress and not args.stress:
        parser.error("--original-stress requires --stress")
    try:
        api = pinned._load(pinned.installed_root() if args.installed else args.source)
        if args.stress:
            from experiments.log_sample import retention

            result = retention.experiment(api, args.stress, original=args.original_stress)
            text = retention.markdown(result)
        else:
            result = evaluate.run(api, worlds.fixtures())
            text = report.markdown(result)
        data = json.dumps(result, indent=2, allow_nan=False)
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "report.md").write_text(text, encoding="utf8", newline="\n")
        (args.out / "results.json").write_text(data + "\n", encoding="utf8", newline="\n")
    except (ValueError, OSError, ImportError, TypeError) as exc:
        parser.exit(2, f"Replay incomplete ({type(exc).__name__}). Check source, dependencies and output.\n")
    arm = "complement" if args.stress else "adaptive"
    print(json.dumps(result["summary"][arm], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
