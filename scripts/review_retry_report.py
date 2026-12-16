"""Build an offline report of the two retry comparisons from a single verified FL read."""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from itertools import permutations
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_retry as base
from scripts import review_retry_budget as batch
from triage import retry_queue as queue

_TEMPLATE = Path(__file__).with_suffix(".html")
_MARKER = "<!--RETRY-->"
_ORDERS = tuple("".join(order) for order in permutations("123"))
_STATS = (
    "tokens",
    "first_tokens",
    "runs",
    "first_passed",
    "first_passed_final",
    "third",
    "latest_passed",
    "oracle",
    *(
        prefix + key
        for prefix in ("", "final_")
        for key in ("passed", "passed_final", "recovered", "regressed", "extra", "improved", "worse")
    ),
)


def _mean(values):
    values = tuple(map(Fraction, values))
    return float(sum(values) / len(values))


def _summary(rows):
    data = {key: _mean(r["means"][key] for r in rows) for key in _STATS}
    data.update(low=min(r["min_tokens"] for r in rows), high=max(r["max_tokens"] for r in rows))
    return data


def _capped(rows):
    return {
        "runs": _mean(r["seen"] for r in rows),
        "tokens": _mean(r["tokens"] for r in rows),
        "passed": _mean(r["selected"]["passed"] for r in rows),
        "passed_final": _mean(r["selected"]["passed_final"] for r in rows),
        "latest": _mean(r["latest"]["passed"] for r in rows),
        "oracle": _mean(r["oracle"] for r in rows),
    }


def project(shared, capped):
    """Only display the strict per-question comparison. Never serialize an input row."""
    by_case = {(r["order"], r["budget"], r["policy"]): r for r in shared}
    per_question = {(r["order"], r["cap"]): r for r in capped if r["policy"] == "clear"}
    expected = {(o, k, p) for o in _ORDERS for k in batch._BUDGETS for p in queue.CONTROLLED}
    base._require(len(by_case) == len(shared) and by_case.keys() == expected)
    base._require(len(per_question) == sum(r["policy"] == "clear" for r in capped))
    base._require(per_question.keys() == {(o, k) for o in _ORDERS for k in (2, 3)})
    for o in _ORDERS:
        first = per_question[o, 2]
        for k in batch._BUDGETS:
            for policy in queue.CONTROLLED:
                row = by_case[o, k, policy]["means"]
                base._require(
                    Fraction(row["first_passed"]) == first["first"]["passed"]
                    and Fraction(row["first_passed_final"]) == first["first"]["passed_final"]
                    and Fraction(row["first_tokens"]) == first["first_tokens"]
                )
    result = {}
    for name in ("mean", *_ORDERS):
        orders = _ORDERS if name == "mean" else (name,)
        result[name] = {
            "shared": {
                str(k): {p: _summary([by_case[o, k, p] for o in orders]) for p in queue.CONTROLLED}
                for k in batch._BUDGETS
            },
            "capped": [_capped([per_question[o, k] for o in orders]) for k in (2, 3)],
        }
    return result


def collect():
    files = base.cost.sources(base.cost.DEFAULT)
    base._require(tuple(path.name for path in files) == base.cost.FILES and len(set(base.cost.FILES)) == 24)
    screens, digests = base.audit._freeze(files)
    capped, shared = base.freeze(screens), batch.freeze(screens, policies=queue.CONTROLLED)
    labels, checks = base.audit.checked_grades(screens, digests, verify_snapshot=True)
    base._require(checks["snapshot"]["files"] == 27 and checks["usage_checked"] == 24)
    return project(
        batch.evaluate(shared, labels, screens.keys()), base._evaluate(screens, capped, labels)["plans"]
    )


def render(data):
    template = _TEMPLATE.read_text(encoding="utf8")
    base._require(template.count(_MARKER) == 1)
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return template.replace(_MARKER, payload.replace("<", r"\u003c"))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        base._require(args.out.suffix.lower() == ".html")
        page = render(collect())
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(page)
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RecursionError,
        ArithmeticError,
        AttributeError,
        IndexError,
    ):
        cli.error("cannot verify learning inputs or create a new local report")
    print("Verified 24 histories, six common orders and three shared budgets.")


if __name__ == "__main__":
    main()
