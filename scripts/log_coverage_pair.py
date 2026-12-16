"""Can a complete follow-up page prove what an earlier query left out?

Render synthetic inputs with the pinned Holmes log tool. Only the evaluator
sees the input rows. The reviewer gets the same two replies in both worlds.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, timedelta
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import holmes_io, log_coverage, trajectory, wording
from triage.log_pages import _counts
from triage.log_preview import split_output

_TOOL = "fetch_pod_logs"
_NORMAL = (250, "synthetic normal")
_FAULT = (250, "synthetic error")
_TAIL = (750, "synthetic heartbeat")
_GAP_S = 5


class _LaterClock(stages._Clock):
    @classmethod
    def now(cls, tz=None):
        return super().now(tz) + timedelta(seconds=_GAP_S)


def _trace(pages):
    """Reconstruct just the visible prefix and its matching archive."""
    messages, calls = [], []
    for i, (params, status, text) in enumerate(pages, 1):
        meta = {"tool_name": _TOOL, "tool_call_id": f"synthetic-{i}"}
        args = json.dumps(params)
        request = {
            "id": meta["tool_call_id"],
            "function": {"name": _TOOL, "arguments": args},
        }
        content = (
            f"Params used for the tool call: {args}. The tool call output follows on the next line.\n"
            f"tool_call_metadata={json.dumps(meta)}\n{text}"
        )
        messages.append({"role": "assistant", "tool_calls": [request]})
        messages.append(
            {
                "role": "tool",
                "tool_call_id": request["id"],
                "name": _TOOL,
                "content": content,
            }
        )
        calls.append({**meta, "result": {"params": params, "status": status, "data": text}})
    answer = json.dumps({"root_causes": [], "not_causes": [{"object": "frontend", "why": "日志无错误"}]})
    messages.append({"role": "assistant", "content": answer})
    return {"messages": messages, "tool_calls": calls, "result": answer}


def _review(record):
    trace = trajectory.review(record)
    view = log_coverage.inspect(record, trace)
    draft = wording.plan(record, trace, None, view, None)
    # Only the first call can be truncated. Never sum counts across calls.
    refs = [p for item in (view or {}).get("items", []) for p in item["pages"] if p["call"] == 1]
    return {
        "prompt": bool(refs),
        "omitted": refs[0]["omitted"] if refs else 0,
        "draft": bool(draft),
        "comparison": refs[0].get("comparison") if refs else None,
    }


def _measure(case, page, clock):
    params, status, text = page
    expected = {
        "namespace": "boutique",
        "pod_name": stages.POD,
        "start_time": pinned._at(0),
        "end_time": pinned._at(1000),
        "filter": case.include,
        "exclude_filter": None,
        "limit": case.limit,
    }
    body, footer = split_output(text)
    counts = _counts(params, body, footer)
    stamp = clock.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    execution = [s for s in footer.splitlines() if s.startswith("- Query executed at:")]
    # The three private messages are unique and lie strictly inside the window.
    eligible = [row for row in case.rows if not case.include or case.include in row[1]]
    shown = eligible[-case.limit :]
    if (
        not holmes_io._same_json(params, expected)
        or execution != [f"- Query executed at: {stamp} (UTC)"]
        or status != "success"
        or counts != (len(case.rows), len(shown), len(eligible), len(eligible) - len(shown))
        or [json.loads(line) for line in body.splitlines()]
        != [{"occurrence": 1, "message": message} for _, message in shown]
    ):
        raise ValueError("unexpected synthetic timing or display")
    total, displayed, available, omitted = counts
    return {
        "total": total,
        "shown": displayed,
        "available": available,
        "omitted": omitted,
    }, set(shown)


def _pair(api, *, filtered):
    reference = None
    truth = {}
    for world, hidden in (("unchanged", _NORMAL), ("replaced", _FAULT)):
        first = stages.Case(
            (hidden, _TAIL),
            include="heartbeat" if filtered else None,
            limit=2 if filtered else 1,
        )
        second = stages.Case((_NORMAL, _TAIL), include=None, limit=2)
        pages = [stages.render(api, first)]
        with patch.object(stages, "_Clock", _LaterClock):
            pages.append(stages.render(api, second))
        before, visible = _measure(first, pages[0], stages._Clock)
        after, later = _measure(second, pages[1], _LaterClock)
        records = [_trace(pages[:1]), _trace(pages)]
        if reference is None:
            reference = records
        elif not holmes_io._same_json(records, reference):
            raise ValueError("the two synthetic histories are distinguishable")
        unseen = set(first.rows) - visible
        missing = unseen - later
        truth[world] = {
            "unseen": len(unseen),
            "recovered": len(unseen & later),
            "missing": len(missing),
            "missing_errors": int(_FAULT in missing),
        }
    # Neither the expected warning nor the edit policy is an experiment precondition.
    return {
        "same_record": True,
        "pages": [before, after],
        "first_only": _review(reference[0]),
        "with_recheck": _review(reference[1]),
        "truth": truth,
    }


def reproduce(source):
    api = pinned._load(source)
    return {
        "version": 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "window_ms": [0, 1000],
        "query_gap_s": _GAP_S,
        "pairs": {
            "limit": _pair(api, filtered=False),
            "filter": _pair(api, filtered=True),
        },
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(args.source)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except (ValueError, OSError, ImportError, TypeError, KeyError, AttributeError):
        cli.exit(2, "Cannot verify the synthetic log coverage pairs or write the report.\n")
    print(json.dumps({"pairs": len(report["pairs"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
