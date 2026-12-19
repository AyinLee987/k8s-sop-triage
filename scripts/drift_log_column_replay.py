"""Replay the sealed #946 first reports against an explicit ticket, without issuing a request."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import drift_log_citation_replay as baseline
from scripts import drift_log_limit_replay as replay
from scripts import log_budget_review as experiment
from triage import decision_log_columns, route_counts
from triage.redecision import require


def contract():
    # Known display aliases for this experiment. The ticket fixes the two
    # queries and *window* counts independently of the authors' column titles.
    def column(title, example, suffix):
        return {
            "headers": [
                example,
                *(title + "（" + key + "）" for key in ("发出号", "Display，发出号", "Matched")),
            ],
            "filter": route_counts.ROUTES["POST /cart"] + suffix,
            "stage": "available",
        }

    return {
        "namespace": "boutique",
        "start_time": "2025-01-01T00:00:00.000Z",
        "end_time": "2025-01-01T00:12:00.000Z",
        "columns": [
            column("POST /cart 完成总数", "完成", ""),
            column("100–999 毫秒候选数", "三位数", route_counts.THREE),
        ],
    }


def _classify(history, draft, ticket):
    result = decision_log_columns.review(history, draft, ticket)
    require(result["state"] == "checked" and not result["unverified_rows"])
    require(len(result["cells"]) == 10)
    return result["cells"]


def run(api, folder=None):
    experiment.materials(api)
    history, bounds = replay._batch(api, False)
    drafts = (
        baseline._local(folder)
        if folder is not None
        else {"U1": baseline._example(bounds, 1), "U3": baseline._example(bounds, 0)}
    )
    ticket = contract()
    report = Counter(drafts=len(drafts))
    for author, draft in drafts.items():
        cells = _classify(history, draft, ticket)
        require(cells == _classify([history[0], *reversed(history[1:])], draft, ticket))
        display = author in baseline._DISPLAY
        baseline._verify(draft, cells, "available" if display else "matched", bounds)
        require(all(c["check"] == ("as_requested" if display else "other_stage") for c in cells))
        report.update(c["check"] for c in cells)
        report["different_stage_drafts"] += int(any(c["check"] == "other_stage" for c in cells))
        report["no_number_source_drafts"] += int(any(c["stage"] == "neither" for c in cells))
        report["matched_header_drafts"] += int("Matched" in draft.splitlines()[0])
    # Counterexample to using just the author-provided header as the decision.
    correct = baseline._example(bounds, 1)
    wrong = baseline._example(bounds, 0)
    require(correct.splitlines()[0] == wrong.splitlines()[0])
    one = next(c for c in _classify(history, correct, ticket) if c["issued"] == 9)
    i, j = one["number_span"]
    changed = correct[:i] + str(bounds[9][0]) + correct[j:]
    bad = [c for c in _classify(history, changed, ticket) if c["check"] != "as_requested"]
    require(len(bad) == 1 and bad[0]["issued"] == 9 and bad[0]["check"] == "other_stage")
    for column in ticket["columns"]:
        column["stage"] = "matched"
    require(all(c["check"] == "as_requested" for c in _classify(history, wrong, ticket)))
    return dict(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--drafts", type=Path, help="Only two fixed, digest-checked synthetic transcripts")
    args = parser.parse_args()
    try:
        print(json.dumps(run(replay.lab.source.pinned._load(args.source), args.drafts), sort_keys=True))
    except Exception:  # noqa: BLE001 - no source contents in diagnostics
        raise SystemExit("Could not verify the log table experiment.") from None
