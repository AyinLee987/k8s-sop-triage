"""Replay public amount observations into an anonymous textfile snapshot. Never read answer files."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from triage.amount_monitor import Reconciler, render

SCHEMA = "boutique-amount-v1"
MAX_BYTES = 512_000


def _unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate JSON field")
    return record


def _linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _load(folder: Path):
    path = folder / "task.json"
    if _linked(folder) or _linked(path) or not path.is_file():
        raise ValueError("expected a regular task file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("task exceeds size limit")
    task = json.loads(data, object_pairs_hook=_unique)
    if not isinstance(task, dict) or task.get("schema") != SCHEMA or not isinstance(task.get("orders"), list):
        raise ValueError("unrecognized task schema")
    return task["orders"]


def _has_grid(rows):
    """Missing or duplicated SKU/quantity combinations make the capture incomplete."""
    grid = {}
    for row in rows:
        if not isinstance(row, dict):
            return False
        sku, q, order = row.get("sku"), row.get("quantity"), row.get("order")
        if (
            not isinstance(sku, str)
            or not re.fullmatch("[A-Z0-9]{10}", sku)
            or type(q) is not int
            or q not in (1, 2, 3)
            or type(order) is not int
            or order not in range(1, 12)
        ):
            return False
        grid.setdefault((sku, q), set()).add(order)
    ids = set().union(*grid.values())
    return (
        len({sku for sku, _ in grid}) == 3
        and len(grid) == len(ids) == 9
        and all(len(values) == 1 for values in grid.values())
    )


def replay(tasks: Path):
    if _linked(tasks) or not tasks.is_dir():
        raise ValueError("expected the public tasks directory")
    monitor = Reconciler()
    folders = [p for p in tasks.iterdir() if re.fullmatch(r"[a-f0-9]{24}", p.name)]
    errors = int(len(folders) != 7)
    for folder in folders:
        try:
            rows = _load(folder)
        except (OSError, ValueError, RecursionError):
            errors += 1
            continue
        errors += int(not _has_grid(rows))
        for row in rows:
            monitor.observe(folder.name, row)
    return monitor.summary(source_errors=errors)


def publish(tasks: Path, destination: Path):
    summary = replay(tasks)
    with (destination / "reconciliation.json").open("x", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
        f.write("\n")
    # Publish a complete textfile with an atomic rename. Each batch owns a fresh directory.
    temp = destination / "reconciliation.tmp"
    target = destination / "reconciliation.prom"
    if target.exists() or _linked(target):
        raise FileExistsError(target)
    with temp.open("x", encoding="ascii", newline="\n") as f:
        f.write(render(summary))
    temp.replace(target)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", type=Path, help="public tasks directory, not a batch root")
    parser.add_argument("--out", required=True, type=Path, help="fresh directory for aggregates")
    args = parser.parse_args()
    try:
        args.out.mkdir(parents=True, exist_ok=False)
        result = publish(args.tasks, args.out)
    except (ValueError, OSError):
        parser.error("expected a public tasks directory and fresh writable output directory")
    print(json.dumps(result, ensure_ascii=False))
    if not result["complete"]:
        return 2
    return int(result["violations"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
