"""Compare a one-term edit on fixed synthetic Holmes inputs. Never refetch a log or run a saved query."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts import cart_exclusion_repro as original
from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import cart_exclusion_retry as retry
from triage import cart_rpc_review, holmes_io

_TRIALS = {
    "quote": 60,
    "convert": 60,
    "probes": 60,
    "read": 60,
    "word_in_description": 60,
    "health_in_description": 60,
    "fits": 39,
    "displaces": 38,
}
_NARROW = r"\bping\b|health"


def _require(ok):
    if not ok:
        raise ValueError("inconsistent filter control")


def _wire(case):
    if case in original._CASES:
        return original._wire(case)
    wire = original._wire("quote")
    if case in ("word_in_description", "health_in_description"):
        detail = "ping failed" if case == "word_in_description" else "unhealthy"
        return wire.replace("desc = synthetic reason", "desc = " + detail)
    _require(case in ("fits", "displaces"))
    # Place a previously visible GetCart pair *before* the nine missing quote errors.
    lines = wire.splitlines()
    row = {"session": "older", "http.req.id": "earlier", "http.req.method": "GET", "http.req.path": "/cart"}
    for i, fields in enumerate(
        (
            {
                "message": "request error",
                "severity": "error",
                "error": original._ERRORS["read"] + "rpc error: code = Unavailable desc = early",
            },
            {"message": "request complete", "http.resp.took_ms": 4, "http.resp.status": 500},
        )
    ):
        stamp = pinned._at(13000 + i)
        lines[original._NOISE + i] = f"[{original._POD}/server] {stamp} " + json.dumps(
            {**row, **fields, "timestamp": stamp}
        )
    return "\n".join(lines)


def _summary(args, text):
    page = cart_rpc_review.reply(args, text)
    _require(page)
    result = {}
    for item in page["groups"]:
        label = item.get("rpc", item["state"])
        _require(label not in result)
        result[label] = item["count"]
    return result


def _trial(api, case, limit):
    batch = retained._parse(api, _wire(case), original._POD)
    preserved = retained._fields(batch)
    args = {**original._ARGS, "limit": limit}
    before, text, _ = original._render(api, batch, args)
    _require(preserved == retained._fields(batch))
    plan = retry.plan(args, text)
    candidate = retry._candidate(args, text)
    action = "preview" if case not in ("displaces", "read") else "review" if case == "displaces" else "none"
    _require((plan["action"] if plan else "none") == action)
    if plan:
        _require(plan["upper"] == 39 and plan["unpaired"] == 9 and plan["excluded"] == 9)
    # Also run the fixed edit in deliberately withheld arms, never on a recorded request.
    alternative = {**args, "exclude_filter": _NARROW}
    _require(holmes_io._same_json(candidate, alternative if action == "preview" else None))
    after, updated, totals = original._render(api, batch, alternative)
    _require(preserved == retained._fields(batch))

    shown_before = {id(r) for r in before}
    shown_after = {id(r) for r in after}
    added = len(shown_after - shown_before)
    lost = len(shown_before - shown_after)
    gap = case in ("quote", "convert", "fits", "displaces")
    _require(added == (9 if gap else 0) and lost == int(case == "displaces"))
    _require(totals["available"] <= (plan["upper"] if plan else 39))
    if gap:
        _require(shown_after - shown_before == {id(batch[original._NOISE + 21 + i * 2]) for i in range(9)})
    if lost:
        _require(shown_before - shown_after == {id(batch[original._NOISE])})
    old, new = _summary(args, text), _summary(alternative, updated)
    read = original._NAMES["read"]
    want = {read: 9} if case == "read" else {"unpaired": 9}
    if case in ("fits", "displaces"):
        want[read] = 1
    _require(old == want)
    if gap:
        want = {original._NAMES["convert" if case == "convert" else "quote"]: 9}
        if case == "fits":
            want[read] = 1
        if case == "displaces":
            want["unpaired"] = 1
    _require(new == want)
    return {
        "action": action,
        "limit": limit,
        "before": old,
        "after": new,
        "added_rows": added,
        "lost_rows": lost,
        "counterfactual_only": candidate is None,
    }, text


def experiment(api):
    results = {}
    initial = {}
    for case, limit in _TRIALS.items():
        results[case], initial[case] = _trial(api, case, limit)
    _require(initial["fits"] == initial["displaces"])
    common = ("quote", "convert", "probes", "word_in_description", "health_in_description")
    _require(len({initial[k] for k in common}) == 1)
    preview = [r for r in results.values() if r["action"] == "preview"]
    return {
        "version": 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "summary": {
            "runs": len(results),
            "previews": len(preview),
            "restored_rows_in_previews": sum(r["added_rows"] for r in preview),
            "displaced_in_previews": sum(r["lost_rows"] for r in preview),
            "identical_first_pages": list(common),
        },
        "cases": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose an unused filename")
    try:
        report = experiment(pinned._load(args.source))
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - never echo raw source or a proposed request
        parser.exit(2, "Cannot verify the narrower log exclusion or write the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
