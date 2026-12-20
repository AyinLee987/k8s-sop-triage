"""Verify a minimal log projection against real pinned frontend requests and observed RPCs."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from triage.holmes_io import parse_object
from triage.product_review import review

from .catalog_path import product_capture
from .product_check import _SESSION


def require(ok: bool, why: str) -> None:
    if not ok:
        raise ValueError(why)


WARNING = "failed to get product recommendations"
PLAIN = "rpc error: code = Unavailable desc = upstream unavailable"
WRAPPED = "failed to get recommended product info (#<item>): " + PLAIN
LIST = "RecommendationService/ListRecommendations"
DETAIL = "ProductCatalogService/GetProduct"
TRIALS = {
    "detail_3_error": (DETAIL, 4),
    "recommendation_error": (LIST, 1),
    "detail_5_error": (DETAIL, 6),
    "another_list": (LIST, 1),
}
ALIASES = ("c2p", "r7q", "k5v")
MESSAGES = ("request started", "serving product page", WARNING, "request complete")


def projection(errors: tuple[str, str | None, str]) -> dict[str, tuple[str, str | None]]:
    # Separate searchable summaries from retained fields. No timestamps, sizes, SKU or identifiers.
    out = {}
    for rid, error in zip(ALIASES, errors, strict=True):
        require(error in (WRAPPED, PLAIN, None), "unexpected projected error")
        for message in MESSAGES:
            key = "L" + str(1 + len(out))
            level = "warning" if message == WARNING else "debug"
            suffix = " status=200" if message == MESSAGES[-1] else ""
            out[key] = (f"{key} rid={rid} {level} {message}{suffix}", error if message == WARNING else None)
    return out


def materials(target: str, retain: bool):
    require(target in ("list", "detail"), "unknown condition")
    middle = PLAIN if target == "list" else WRAPPED
    return projection((WRAPPED, middle if retain else None, PLAIN))


def _normalized(value: str) -> str:
    if value == PLAIN:
        return PLAIN
    if re.fullmatch(r"failed to get recommended product info \(#[A-Z0-9]{10}\): " + re.escape(PLAIN), value):
        return WRAPPED
    raise ValueError("unexpected raw error")


def measure(root: Path, rows: list[dict]) -> dict:
    require([r["case"] for r in rows] == list(TRIALS), "incomplete trials")
    batches = {}
    for row in rows:
        case = row["case"]
        method, count = TRIALS[case]
        require(row["observed_failure"] == [f"/hipstershop.{method} Unavailable"], "client observation")
        require((row["http_status"], row["displayed"], row["get_product"]) == (200, 0, count), "page or RPCs")
        lines = (root / (case + ".jsonl")).read_bytes().splitlines()
        events = [parse_object(line) for line in lines]
        require(tuple(e["message"] for e in events) == MESSAGES, "unexpected event order")
        require([i for i, e in enumerate(events) if "error" in e] == [2], "error location")
        batches[case] = events
    require(len({b[0]["http.req.id"] for b in batches.values()}) == len(rows), "reused request")
    report = []
    for case, batch in batches.items():
        method, _ = TRIALS[case]
        target = "list" if method == LIST else "detail"
        body = (root / (case + ".html")).read_bytes()

        def assess(events, body=body):
            logs = b"\n".join(json.dumps(e).encode() for e in events)
            return review(http_status=200, body=body, logs=logs, session=_SESSION, expected_cards=4)

        decision = assess(batch)
        require(
            (decision.status, decision.visible_cards, decision.stage) == ("violation", 0, target + "_rpc"),
            "page join",
        )
        require(decision.rpc_code == "Unavailable", "different status")
        if case in {"another_list", "detail_3_error"}:
            continue
        before, after = batches["detail_3_error"], batches["another_list"]
        require(assess(before + after).stage == "unverified", "other requests used")
        for retain in (True, False):
            selected = [e.copy() for e in batch]
            if not retain:
                selected[2].pop("error")
            mixed = assess(before + selected + after)
            require(mixed.warning_line == 7, "citation displaced")
            require(mixed.stage == (target + "_rpc" if retain else "unrecognized"), "mixed log attribution")
            values = tuple(
                _normalized(b[2]["error"]) if "error" in b[2] else None for b in (before, selected, after)
            )
            require(projection(values) == materials(target, retain), "display differs from capture")
        report.append({"client_error": method, "get_product": TRIALS[case][1], "stage": decision.stage})
    require(materials("list", False) == materials("detail", False), "hidden information leak")
    return {"requests": len(rows), "targets": report, "mixed_checks": 4, "missing_request_checks": 2}


def run(source: Path) -> dict:
    with product_capture(source, neutral=True) as (root, rows):
        return measure(root, rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), indent=2))
