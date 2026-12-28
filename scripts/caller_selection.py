"""Selection on exported frontend records. No Tempo client or inferred backend data."""

import csv
import json
import sys
from pathlib import Path

from experiments.business.product_wire import compare

SOURCE = (
    Path(__file__).resolve().parents[1]
    / "tests"
    / "fixtures"
    / "product_wire_windows.json"
)
HTTP = "GET /product"
GET = "hipstershop.ProductCatalogService/GetProduct"
LIST = "hipstershop.RecommendationService/ListRecommendations"
METHODS = (GET, LIST)
FILTERS = (
    "all",
    "methods",
    "frontend",
    "recommendation",
    "rec_to_catalog",
    "branch",
    "branch_methods",
)
CASES = ("normal", "list_error", "detail_error")
HEAD = (
    "export",
    "page",
    "scope",
    "available_source",
    "returned",
    "goal",
    "accepted",
    "matched",
    "export_loss",
    "filter_loss",
    "other_page",
    "this_product",
    "remaining",
)


def select(rows, scope, external_parent=None):
    if scope not in FILTERS:
        raise ValueError("unknown filter")
    if scope in ("recommendation", "rec_to_catalog"):
        # This dataset has only the Go frontend export. Absence is a source limitation.
        return {}
    if scope.startswith("branch"):
        parents = [
            i
            for i, r in rows.items()
            if r["method"] == HTTP and r["parent"] == external_parent
        ]
        if len(parents) != 1:
            raise ValueError("no unique upstream link")
        root = parents[0]
        rows = {i: r for i, r in rows.items() if i == root or r["parent"] == root}
    if scope.endswith("methods"):
        rows = {i: r for i, r in rows.items() if r["method"] in METHODS}
    return rows


def evaluate(case, partial):
    compare(case, partial=partial)
    rows = {row["id"]: row for batch in case["batches"] for row in batch}
    for ticket, name in zip(case["tickets"], CASES, strict=True):
        key = ticket["parent"]
        linked = set(select(rows, "branch", key))
        receipts = ticket["received"]
        target = {
            e["id"]
            for e in receipts
            if e["method"] == LIST or (e["method"] == GET and e.get("detail"))
        }
        current = {
            e["id"] for e in receipts if e["method"] == GET and not e.get("detail")
        }
        accepted = target.intersection(rows)
        if len(current) != 1 or not current <= linked or not accepted <= linked:
            raise ValueError("inconsistent upstream or receipt")
        for scope in FILTERS:
            visible = set(select(rows, scope, key))
            source = int(scope not in ("recommendation", "rec_to_catalog"))
            matched = len(target & visible)
            other = len(visible - linked)
            initial = len(visible & current)
            yield (
                "partial" if partial else "full",
                name,
                scope,
                source,
                len(visible),
                len(target),
                len(accepted),
                matched,
                len(target - accepted),
                len(accepted - visible) if source else "",
                other,
                initial,
                len(visible) - other - initial - matched,
            )


def report():
    yield HEAD
    cases = json.loads(SOURCE.read_text(encoding="utf8"))
    for case, partial in zip(cases, (False, True), strict=True):
        yield from evaluate(case, partial)


if __name__ == "__main__":
    csv.writer(sys.stdout, lineterminator="\n").writerows(report())
