"""Compare fixed synthetic exclusions on identical parsed objects using hash-locked Holmes code."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import cart_exclusion, cart_rpc_review, holmes_io, log_funnel
from triage.log_preview import split_output

_POD = "frontend-synthetic"
_NAMES = {
    "quote": "shippingservice.GetQuote",
    "convert": "currencyservice.Convert",
    "read": "cartservice.GetCart",
}
# Independent of the classifier's strings. Never supply a historical filter to the log tool.
_ERRORS = {
    "quote": "failed to get shipping quote: ",
    "convert": "failed to get shipping quote: failed to convert currency for shipping cost: ",
    "read": "could not retrieve cart: ",
}
_ARGS = {
    "namespace": "boutique",
    "pod_name": _POD,
    "start_time": pinned._at(0),
    "end_time": pinned._at(16000),
    "filter": "rpc error|http.resp.status",
    "exclude_filter": "ping|health",
    "limit": 60,
}
_PATH = r'"http\.req\.path"\s*:\s*"/(?:_healthz|ping)"'
_ARMS = {
    "broad": {},
    "more_rows": {"limit": 120},
    "path_only": {"exclude_filter": _PATH},
    "no_exclusion": {"exclude_filter": None},
}
_CASES = ("quote", "convert", "probes", "read")
_NOISE = 12283


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic cart exclusion result")


def _wire(case):
    """The two RPC failures and the probe-only control share all 30 displayed lines."""
    _require(case in _CASES)
    lines = []

    def add(at, row):
        stamp = pinned._at(at)
        lines.append(f"[{_POD}/server] {stamp} " + json.dumps({**row, "timestamp": stamp}))

    for i in range(_NOISE):
        add(i, {"message": "background event"})
    for i in range(21):
        add(13000 + i, {"message": "background response", "http.resp.status": 200})
    for i in range(9):
        at = 14000 + i * 10
        request = {
            "session": f"example-{i}",
            "http.req.id": f"synthetic-{i}",
            "http.req.method": "GET",
            "http.req.path": "/cart",
        }
        if case == "probes":
            # No matching error was in this batch. An unrelated probe was logged instead.
            add(
                at,
                {
                    "message": "probe",
                    "http.req.path": "/_healthz" if i % 2 else "/ping",
                    "http.resp.status": 200,
                },
            )
        else:
            add(
                at,
                {
                    **request,
                    "message": "request error",
                    "severity": "error",
                    "error": _ERRORS[case] + "rpc error: code = Unavailable desc = synthetic reason",
                },
            )
        add(at + 1, {**request, "message": "request complete", "http.resp.took_ms": 4, "http.resp.status": 500})
    return "\n".join(lines)


def _render(api, original, args):
    """Run the original filtering and formatting functions with one fixed execution clock."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (pinned.BASE + timedelta(seconds=17)).astimezone(tz)

    params = api.FetchPodLogsParams(**args)
    _require(holmes_io._same_json(params.model_dump(), args))
    shown, count, fallback, other, removed, excluded = api.filter_logs(list(original), params)
    _require(not fallback and not other and removed == _NOISE and len(original) == _NOISE + 39)
    _require(count == 39 - excluded and len(shown) == min(count, args["limit"]))
    body = api.format_logs(logs=shown, display_container_name=False)
    with patch.dict(api.add_metadata.__globals__, datetime=Clock):
        metadata = api.add_metadata(
            params=params,
            total_count=len(original),
            filtered_logs=shown,
            filtered_count_before_limit=count,
            used_substring_fallback=fallback,
            exclude_used_substring_fallback=other,
            removed_by_include_filter=removed,
            removed_by_exclude_filter=excluded,
            has_multiple_containers=False,
        )
    text = "\n".join([body, *metadata])
    totals = log_funnel.filtering(args, text)
    _require(
        totals
        == {"total": _NOISE + 39, "matched": 39, "excluded": excluded, "available": count, "shown": len(shown)}
    )
    return shown, text, totals


def _check(case, arm, original, shown, text, counts):
    args = {**_ARGS, **_ARMS[arm]}
    # Independently specify source positions. Merely recovering nine arbitrary lines is insufficient.
    dropped = (case != "read" and arm in ("broad", "more_rows")) or (case == "probes" and arm == "path_only")
    skipped = {_NOISE + 21 + 2 * i for i in range(9)} if dropped else set()
    expected = [row for i, row in enumerate(original) if i >= _NOISE and i not in skipped]
    _require(len(expected) == len(shown) and all(a is b for a, b in zip(expected, shown, strict=True)))
    _require(split_output(text)[0].splitlines() == [r.content for r in expected])
    _require(counts["excluded"] == len(skipped))
    event = cart_rpc_review.reply(args, text)
    _require(event and event["shown"] == len(shown) and event["omitted"] == 0 and len(event["groups"]) == 1)
    group = event["groups"][0]
    caller = _NAMES.get(case) if not dropped else None
    _require(group["count"] == 9 and group.get("rpc") == caller)
    _require(group["state"] == ("caller" if caller else "unpaired"))
    _require(group.get("code") == ("Unavailable" if caller else None))
    risk = cart_exclusion.inspect(args)
    _require(bool(risk) == (arm in ("broad", "more_rows")))
    if risk:
        observation = cart_exclusion.reply(args, text)
        _require(observation and observation["counts"] == counts)
        _require(observation.get("unpaired", 0) == (0 if caller else 9))
    return {
        "visible": len(shown),
        "excluded": counts["excluded"],
        "paired": 9 if caller else 0,
        "caller": caller,
        "probes_shown": 9 if case == "probes" and not dropped else 0,
    }


def experiment(api):
    first = {}
    results = {}
    for case in _CASES:
        original = retained._parse(api, _wire(case), _POD)
        fields = retained._fields(original)
        results[case] = {}
        for arm, changes in _ARMS.items():
            args = {**_ARGS, **changes}
            shown, text, counts = _render(api, original, args)
            _require(retained._fields(original) == fields)
            results[case][arm] = _check(case, arm, original, shown, text, counts)
            if arm == "broad":
                first[case] = text
            elif arm == "more_rows":
                _require(text == first[case])
    _require(first["quote"] == first["convert"] == first["probes"] and first["read"] != first["quote"])
    return {
        "version": 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "summary": {
            "batches": len(_CASES),
            "renders": len(_ARMS) * len(_CASES),
            "lines_per_batch": _NOISE + 39,
            "matched": 39,
            "same_initial_response": ["quote", "convert", "probes"],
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
    except Exception:  # noqa: BLE001 - never print upstream diagnostics or raw rows
        parser.exit(2, "Cannot verify the pinned synthetic cart exclusion controls or write the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
