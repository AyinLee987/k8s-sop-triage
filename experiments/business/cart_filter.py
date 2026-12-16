"""Run the pinned Holmes log filters on synthetic events from the pinned cart handler."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import cart_rpc_review, holmes_io, log_funnel, visible_failures
from triage.log_preview import split_output

from . import catalog_path, upstream

_TEST = "TestCartLogFilter"
_POD = "frontend-synthetic"
_ARGS = {
    "namespace": "boutique",
    "pod_name": _POD,
    "start_time": pinned._at(0),
    "end_time": pinned._at(4000),
    "exclude_filter": None,
}
# These controls are authored independently. Never execute a saved request.
_STATUS = r'"http\.resp\.status":500'
_CART = r'"http\.req\.path":"/cart"'
_DONE = "request complete"
_QUERIES = {
    "status": _STATUS,
    "cart_completion": _CART + ".*" + _DONE,
    "cart_status": r'"http\.req\.method":"GET",' + _CART + ".*" + _STATUS,
    "status_completion": _STATUS + ".*" + _DONE,
    "both_events": r'"message":"request (error|complete)"',
    "one_id": r'"http\.req\.id":"example-4"',
}
_OUTCOMES = [
    ("cartservice.GetCart", "Unavailable"),
    ("currencyservice.Convert", "Unavailable"),
    ("shippingservice.GetQuote", "Unavailable"),
    ("shippingservice.GetQuote", "Unimplemented"),
]
_SEQUENCES = {
    "serial": tuple(range(19)),
    # Change only container order. Keep application clocks and per-ID order.
    "interleaved": (0, 4, 8, 12, 16, 1, 5, 9, 13, 17, 2, 6, 10, 14, 3, 7, 11, 15, 18),
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected cart filter observation")


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_FILTER ")


def _check(lines):
    _require(type(lines) is list and len(lines) == 19)
    for i, line in enumerate(lines):
        row = holmes_io.parse_object(line)
        _require(row["http.req.id"] == f"example-{1 + i // 4}" and row["session"] == "viewer")
        _require(row["http.req.method"] == "GET" and row["http.req.path"] == "/cart")
        event = (
            "request complete"
            if i == 18
            else ("request started", "view user cart", "request error", "request complete")[i % 4]
        )
        _require(
            row["message"] == event and row["severity"] == ("error" if event == "request error" else "debug")
        )
        _require(("error" in row) == (event == "request error"))
        if event == "request complete":
            _require(row["http.resp.status"] == (200 if i == 18 else 500) and row["http.resp.took_ms"] == 4)
        else:
            _require("http.resp.status" not in row)


def _wire(lines, order):
    return "\n".join(f"[{_POD}/server] {pinned._at(2000 + j)} {lines[i]}" for j, i in enumerate(order))


def _eligible(name):
    failed = (3, 7, 11, 15)
    if name == "cart_completion":
        return (*failed, 18)
    if name == "one_id":
        return (12, 13, 14, 15)
    if name == "both_events":
        return (2, 3, 6, 7, 10, 11, 14, 15, 18)
    return failed


def _render_checked(api, original, order, args, eligible):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (pinned.BASE + timedelta(seconds=5)).astimezone(tz)

    limit = args["limit"]
    params = api.FetchPodLogsParams(**args)
    _require(holmes_io._same_json(params.model_dump(), args))
    shown, count, fallback, other, removed, excluded = api.filter_logs(list(original), params)
    available = [i for i in order if i in eligible]
    wanted = available[-limit:]
    _require(not fallback and not other and excluded == 0 and removed == len(original) - len(available))
    _require(count == len(available) and len(shown) == len(wanted))
    _require(all(row is original[order.index(i)] for row, i in zip(shown, wanted)))
    body = api.format_logs(logs=shown, display_container_name=False)
    with patch.dict(api.add_metadata.__globals__, datetime=Clock):
        footer = api.add_metadata(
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
    text = "\n".join([body, *footer])
    _require(
        log_funnel.filtering(args, text)
        == {
            "total": len(original),
            "matched": count,
            "excluded": 0,
            "available": count,
            "shown": len(wanted),
        }
    )
    return args, text, wanted


def _render(api, original, order, name, limit):
    args = {**_ARGS, "filter": _QUERIES[name], "limit": limit}
    return _render_checked(api, original, order, args, _eligible(name))


def _score(page):
    args, text, wanted = page
    lines, _ = split_output(text)
    # A request may first appear only at completion when its error is absent.
    obs = sorted(visible_failures.current_page(lines, args), key=lambda x: x.completion_line)
    _require([wanted[x.completion_line - 1] for x in obs] == [i for i in wanted if i in (3, 7, 11, 15, 18)])
    pairs = []
    for item in obs:
        i = wanted[item.completion_line - 1]
        if i == 18:
            _require(item.status == 200 and item.error_line is None)
            continue
        _require(item.status == 500)
        if i - 1 not in wanted:
            _require(item.error_line is None)
            continue
        _require(item.error_line is not None and wanted[item.error_line - 1] == i - 1)
        site, method, code = cart_rpc_review._group(item)
        _require(site == "caller" and (method, code) == _OUTCOMES[i // 4])
        pairs.append(i // 4 + 1)
    return {
        "shown": len(wanted),
        "failed_completions": sum(x.status == 500 for x in obs),
        "paired": len(pairs),
        "paired_request_numbers": pairs,
    }


def experiment(api, lines):
    _check(lines)
    result = {}
    for label, order in _SEQUENCES.items():
        original = retained._parse(api, _wire(lines, order), _POD)
        before = retained._fields(original)
        result[label] = {}
        for name in _QUERIES:
            result[label][name] = {
                str(limit): _score(_render(api, original, order, name, limit)) for limit in (3, 60)
            }
            _require(retained._fields(original) == before)
    summary = {
        "requests": 5,
        "failed_requests": 4,
        "lines": 19,
        "renders": len(result) * len(_QUERIES) * 2,
        "completion_only_large_limit_pairs": sum(
            observations[name]["60"]["paired"]
            for observations in result.values()
            for name in ("status", "cart_completion", "cart_status", "status_completion")
        ),
        "both_events_pairs": {
            label: [obs["both_events"][k]["paired"] for k in ("3", "60")] for label, obs in result.items()
        },
        "one_id_pairs": {
            label: [obs["one_id"][k]["paired"] for k in ("3", "60")] for label, obs in result.items()
        },
    }
    return {"summary": summary, "observations": result}


def run(source, holmes, repeats):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    api = pinned._load(holmes)
    result = experiment(api, capture(source))
    for _ in range(repeats - 1):
        _require(holmes_io._same_json(result, experiment(api, capture(source))))
    return {
        "version": 1,
        "synthetic": True,
        "revision": upstream.REVISION,
        "holmes": pinned.SHA,
        "repeats": repeats,
        **result,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--holmes", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.holmes, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify cart log observations.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
