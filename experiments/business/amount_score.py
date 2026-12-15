"""Validate and score paired billing tasks; missing and malformed predictions stay in the denominator."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from .amount import CASES, FORECAST, PRICES, SCHEMA, VISIBLE, signature, split
from .lab import _write
from .score import read
from .upstream import REVISION


def _same(a, b):
    # Avoid Python treating boolean and floating-point fields as integer order IDs or cents.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def validate(task, truth):
    case = truth["case"]
    obj, mechanism = CASES[case]
    seen = {}
    for field in ("orders", "forecast"):
        for row in task[field]:
            index = row["order"]
            if type(index) is not int or index in seen:
                raise ValueError("invalid or duplicate order number")
            seen[index] = (row["sku"], row["quantity"])
    if set(seen) != set(range(1, len(VISIBLE + FORECAST) + 1)) or set(seen.values()) != set(
        VISIBLE + FORECAST
    ):
        raise ValueError("incomplete price/quantity grid")
    rows = []
    for index in sorted(seen):
        sku, q = seen[index]
        if type(q) is not int:
            raise ValueError("expected integer quantity")
        unit, shipping = PRICES[sku]
        cart, receipt, charge = (unit * q + shipping + delta for delta in signature(case, sku, q))
        rows.append(
            {
                "sku": sku,
                "quantity": q,
                "unit": unit,
                "shipping": shipping,
                "order_unit": unit // 100 * 100 if case == "M05" and q > 1 else unit,
                "order_shipping": shipping,
                "cart": cart,
                "receipt": receipt,
                "charge": charge,
            }
        )
    expected, changes = split(rows)
    if not _same(task, expected) or not _same(
        truth, {"case": case, "object": obj, "mechanism": mechanism, **changes}
    ):
        raise ValueError("observations or key inconsistent with this benchmark")


def _well_formed(rows, eligible):
    if not isinstance(rows, list) or len(rows) > len(eligible):
        return False
    seen = set()
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != 4
            or any(type(n) is not int for n in row)
            or row[0] not in eligible
            or row[0] in seen
        ):
            return False
        seen.add(row[0])
    return True


def grade_one(task, truth, reply):
    validate(task, truth)
    metrics = ("object", "mechanism", "effects", "forecast")
    if (
        not isinstance(reply, dict)
        or set(reply) != set(metrics)
        or reply["object"] not in (None, "checkoutservice", "frontend")
        or reply["mechanism"] not in [m for _, m in CASES.values()]
        or not _well_formed(reply["effects"], {o["order"] for o in task["orders"]})
        or not _well_formed(reply["forecast"], {o["order"] for o in task["forecast"]})
    ):
        return dict.fromkeys(("valid", *metrics, "joint"), False)
    hits = {k: reply[k] == truth[k] for k in ("object", "mechanism")}
    hits.update({k: sorted(reply[k]) == sorted(truth[k]) for k in ("effects", "forecast")})
    return {"valid": True, **hits, "joint": all(hits.values())}


def score(batch: Path, replies: Path):
    key = read(batch / "private" / "answers.json")
    answers = key["answers"]
    if (
        key["schema"] != SCHEMA
        or key["upstream"] != REVISION
        or len(answers) != len(CASES)
        or {a["case"] for a in answers.values()} != set(CASES)
        or any(not re.fullmatch(r"[0-9a-f]{24}", i) for i in answers)
    ):
        raise ValueError("expected one complete amount suite")
    if {path.name for path in replies.iterdir()} - {f"{i}.json" for i in answers}:
        raise ValueError("unrecognized prediction files")
    results = {}
    for key, truth in answers.items():
        task = read(batch / "tasks" / key / "task.json")
        path = replies / f"{key}.json"
        try:
            reply = read(path)
        except (ValueError, RecursionError, OSError):
            reply = None
        results[key] = {"case": truth["case"], "missing": not path.exists(), **grade_one(task, truth, reply)}
    metrics = ("missing", "valid", "object", "mechanism", "effects", "forecast", "joint")
    summary = {m: sum(v[m] for v in results.values()) for m in metrics}
    return {"total": len(results), **summary, "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("replies", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = score(args.batch, args.replies)
    _write(args.out, result)
    print(json.dumps({k: v for k, v in result.items() if k != "results"}))


if __name__ == "__main__":
    main()
