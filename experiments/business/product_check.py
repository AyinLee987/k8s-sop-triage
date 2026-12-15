"""Compare HTTP, quantity, link checks and same-request log review on a local Go fixture."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage.product_review import review

from . import upstream
from .catalog_path import product_capture

_SESSION = "b05e0001-1234-4000-a222-000000000000"
# One fixed four-card expectation, then two separate controls with a configured small catalog.
_CASES = {
    "zero": ("violation", "no_warning_observed"),
    "one": ("violation", "no_warning_observed"),
    "five": ("ok", "no_warning_observed"),
    "recommendation_error": ("violation", "list_rpc"),
    "detail_3_error": ("violation", "detail_rpc"),
    "detail_5_error": ("violation", "detail_rpc"),
    "primary_error": ("failed", "http_failure"),
    "duplicate": ("violation", "no_warning_observed"),
}


def measure(directory: Path, rows: list[dict]):
    if [row["case"] for row in rows] != list(_CASES):
        raise ValueError("unexpected product capture cases")
    logs = [(directory / (label + ".jsonl")).read_bytes() for label in _CASES]
    report, controls = [], []
    mismatches = checks = 0
    for i, row in enumerate(rows):
        label = row["case"]
        body = (directory / (label + ".html")).read_bytes()
        http = row["http_status"]

        def evaluate(events, expected=4, *, page=body, code=http):
            return review(http_status=code, body=page, logs=events, session=_SESSION, expected_cards=expected)

        # The reviewer sees no label, RPC counter, injection metadata, or service identity.
        decision = evaluate(logs[i])
        if (decision.status, decision.stage) != _CASES[label]:
            raise ValueError(f"unexpected {label} assessment")
        if http == 200:
            if decision.visible_cards != row["displayed"]:
                raise ValueError("card reader differs from Go observation")
            if (decision.warning_line is not None) != row["recommendation_warning"]:
                raise ValueError("warning differs from Go observation")
            for j, other in enumerate(logs):
                if j == i:
                    continue
                swapped = evaluate(other)
                if swapped.stage != "unverified" or swapped.status != decision.status:
                    raise ValueError("unrelated request used to explain a page")
                mismatches += 1
            if evaluate(b"".join(reversed(logs))).stage != decision.stage:
                raise ValueError("unrelated rows displaced the matching request")
            checks += 1
        report.append({"case": label, "http_status": http, **decision.as_dict()})
        if label in ("zero", "one"):
            expected = 0 if label == "zero" else 1
            limited = evaluate(logs[i], expected)
            if limited.status != "ok":
                raise ValueError("small catalog control was rejected")
            controls.append({"case": label, "expected_cards": expected, "status": limited.status})
    pages = [r for r in report if r["http_status"] == 200]
    return {
        "revision": upstream.REVISION,
        "expected_cards": 4,
        "pages_with_http_200": len(pages),
        "count_mismatches": sum(r["visible_cards"] != 4 for r in pages),
        "violations": sum(r["status"] == "violation" for r in pages),
        "linked_rpc_warnings": sum(r["stage"] in {"list_rpc", "detail_rpc"} for r in pages),
        "mismatched_requests_rejected": mismatches,
        "mixed_log_checks": checks,
        "small_catalog_controls": controls,
        "cases": report,
    }


def run(source: Path) -> dict:
    with product_capture(source) as (directory, rows):
        return measure(directory, rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="pinned repository root or src")
    args = parser.parse_args()
    print(json.dumps(run(args.source), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
