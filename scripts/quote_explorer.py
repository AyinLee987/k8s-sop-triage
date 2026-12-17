"""Build a self-contained inspection of the controlled v4 quote correction experiment."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from experiments.business import quote_batch, upstream
from scripts import (
    coach_dispatch,
    log_window_repro,
    quote_batch_trial,
    quote_probe_dispatch,
    quote_report_trial,
)
from scripts.trajectory_review import write
from triage import (
    holmes_io,
    quote_batch_review,
    quote_inquiry,
    quote_statement,
    quote_targets,
)


def _require(ok):
    if not ok:
        raise ValueError("unverified quote explorer")


def _screen(session, read, arm):
    first, indexes, checks, size = quote_report_trial._freeze(session, read, arm)
    (group,) = quote_targets.fresh(first)
    picked = tuple(group.targets[i] for i in indexes)
    shown = []
    if picked:
        # Recheck exactly what reached the client. Never pass a raw line,
        # request ID, trial name or free-form tool field to the HTML.
        result = holmes_io.parse_object(session.history[-1]["result"]["data"])
        _require(quote_batch_review.review(picked, result))
        positions = {r["request"]: (i, r) for i, r in enumerate(result["rows"], 1)}
        for index, target in zip(indexes, picked, strict=True):
            pos, row = positions[target.request]
            view = quote_inquiry.observations(target, {"all": row})
            verdicts = {}
            for claim in quote_statement.CLAIMS:
                value, _ = quote_statement._test(view, claim)
                verdicts[claim] = value
            shown.append(
                {
                    "index": index,
                    "row": pos,
                    "peer": view["registered"],
                    "handled": view["handled"],
                    "codes": [view[k] for k in quote_statement._RETURNS],
                    "verdicts": verdicts,
                }
            )
    decisions = {}
    for check in checks:
        verdicts = [r["verdicts"][check.claim] for r in shown]
        _require(check.confirmed == verdicts.count(True) and check.refuted == verdicts.count(False))
        decisions[check.claim] = {
            "state": check.state,
            "yes": check.confirmed,
            "no": check.refuted,
            "unknown": check.unknown,
            "edit": check.replacement,
        }
    refs = [[item.error_line, item.completion_line] for item in group.targets]
    return first, checks, indexes, refs, {"bytes": size, "rows": shown, "decisions": decisions}


def project(api, logs, groups):
    quote_batch._validate(groups)
    pages = []
    initial = {}
    for group in groups:
        screens = {}
        references = None
        for arm in quote_report_trial._ARMS:
            session = quote_probe_dispatch.BatchSession(api, logs, group["lines"])
            first, checks, indexes, refs, screen = _screen(session, quote_batch_trial._reader(group), arm)
            _require(holmes_io._same_json(first, initial.setdefault(len(refs), first)))
            _require(references is None or refs == references)
            references = refs
            score = quote_report_trial._score(group["observations"], indexes, checks)
            _require(not score["false_edits"] and not score["wrong_confirmations"])
            screens[arm] = screen
        pages.append({"refs": references, "scope": quote_statement.scope(len(references)), "screens": screens})
    _require(not api.counts.errors and not api.counts.backend_calls)
    _require(pages[:3] == pages[3:6])
    return {
        "pages": pages[:3] + pages[6:],
        "claims": quote_statement.CLAIMS,
        "frontend": upstream.REVISION,
        "holmes": log_window_repro.SHA,
    }


def render(api, logs, groups):
    data = project(api, logs, groups)
    text = json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    _require(template.count("<!--EVIDENCE-->") == 1)
    return template.replace("<!--EVIDENCE-->", text.replace("<", r"\u003c"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "logs-source", "frontend", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        html = render(
            coach_dispatch._dispatcher(args.source),
            log_window_repro._load(args.logs_source),
            quote_batch.capture(args.frontend),
        )
        write(args.out, html)
    except Exception:  # noqa: BLE001 - do not publish local observations or paths
        parser.exit(2, "Cannot build the controlled quote explorer.\n")


if __name__ == "__main__":
    main()
