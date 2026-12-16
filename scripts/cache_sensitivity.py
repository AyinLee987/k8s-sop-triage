"""Price hypothetical protected log compaction on the fixed, uncompressed learning cohort.

No API calls. A reference-token reduction is assumed to remove the same number
of billed input tokens. The original calls, outputs and tool choices stay fixed.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_table_eval, trajectory_cost
from triage import grading_feedback, holmes_io
from triage.cache_sensitivity import scenarios


def _run(data, count, *, split_last):
    if (
        data.get("prompt_version") != "v4"
        or data.get("usage_incomplete", False) is not False
        or data.get("record_only")
        or holmes_io.problem(data)
        or grading_feedback.verified_assignment(data)
    ):
        raise ValueError("expected complete ordinary V4 records")
    usage, calls = trajectory_cost.audit(data)
    layout = log_table_eval.measure(data, calls, count, modes=("protected",))["protected"]
    cached, uncached, removed = usage["cached_tokens"], usage["uncached_input"], layout["carried_removed"]
    if split_last:
        # This variant assumes the single metadata record is the last model call
        # and that it saw every log message once. Neither is required by the base case.
        last = (usage["last_cached_tokens"], usage["last_uncached_input"], layout["removed"])
        earlier = tuple(n - k for n, k in zip((cached, uncached, removed), last, strict=True))
        parts = [earlier, last]
    else:
        parts = [(cached, uncached, removed)]
    return parts, Counter(
        cached_input=cached,
        uncached_input=uncached,
        log_calls=layout["calls"],
        messages_changed=layout["packed"],
        messages_restored=layout["verified"],
        carried_reference_tokens=layout["carried"],
        removed_reference_tokens=removed,
    )


def collect(count, *, split_last=False, **options):
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in files) != trajectory_cost.FILES or len(set(files)) != len(files):
        raise ValueError("incomplete learning cohort")
    runs, totals = [], Counter()
    for path in files:
        parts, counts = _run(holmes_io.read_response(path), count, split_last=split_last)
        runs.append(parts)
        totals.update(counts)
    return {
        "version": 1,
        "design": "hypothetical_protected_log_layout",
        "cost_unit": "one_uncached_input_token",
        "removed_input_assumption": "one_for_one_reference_tokens",
        "segments": "assume_final_usage_separate" if split_last else "per_investigation",
        "counts": dict(totals),
        **scenarios(runs, **options),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--tokenizer", required=True, type=Path, help="pinned local vocabulary from LOG_TABLE.md")
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument(
        "--cached-bp",
        type=int,
        required=True,
        help="relative cache hit price, 10000 means equal to an uncached input",
    )
    cli.add_argument(
        "--loss-bp",
        type=int,
        action="append",
        help="fraction of surviving hits lost, in basis points. Repeat for several scenarios.",
    )
    cli.add_argument(
        "--extra-per-run",
        type=int,
        default=0,
        help="assumed extra cost per changed investigation in uncached input units",
    )
    cli.add_argument(
        "--assume-last",
        action="store_true",
        help="also constrain deletions by treating metadata.usage as the final model request",
    )
    args = cli.parse_args(argv)
    losses = args.loss_bp or [0, 50, 100, 500, 1000]
    if (
        args.extra_per_run < 0
        or args.extra_per_run >= 2**63
        or not all(0 <= v <= 10000 for v in [args.cached_bp, *losses])
    ):
        cli.error("basis points must be in [0, 10000] and overhead a nonnegative counter")
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = collect(
            log_table_eval.local_tokenizer(args.tokenizer),
            split_last=args.assume_last,
            cached_bp=args.cached_bp,
            loss_points=losses,
            extra_per_run=args.extra_per_run,
        )
        payload = json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(payload)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
        ImportError,
        OverflowError,
        RecursionError,
        IndexError,
    ):
        cli.error("cannot verify learning inputs and tokenizer or create report")
    print(
        json.dumps(
            {
                k: report[k]
                for k in (
                    "runs",
                    "changed_runs",
                    "removed",
                    "break_even_loss_pct_min",
                    "break_even_loss_pct_max",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
