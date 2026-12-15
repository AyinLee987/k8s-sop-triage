"""Run the pinned Holmes log parser/filter on synthetic input only. No Holmes installation or cluster."""

from __future__ import annotations

import argparse
import ast
import json
import logging
import re
import sys
import typing
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from triage.log_precision import (
    HASHES as HASHES,
    SHA,
    check_loaded,
    install,
    installed_root,
    verified as _verified,
)


def _load(source):
    """Only compile named upstream definitions after *all* source hashes pass. Never import Holmes."""
    files = _verified(source)
    from pydantic import BaseModel, field_validator

    # The pinned utility module only imports standard library modules and dateutil.
    utils = {"__name__": "pinned_holmes_utils"}
    exec(compile(files["utils.py"], "utils.py", "exec", dont_inherit=True), utils)  # noqa: S102 - pinned SHA-256
    env = {
        "__name__": "pinned_holmes_log_filter",
        "BaseModel": BaseModel,
        "field_validator": field_validator,
        "Optional": typing.Optional,
        "List": list,
        "Tuple": tuple,
        "re": re,
        "logging": logging,
        "datetime": datetime,
        "timezone": timezone,
        "ThreadPoolExecutor": ThreadPoolExecutor,
        "as_completed": as_completed,
        "process_timestamps_to_int": utils["process_timestamps_to_int"],
        "to_unix_ms": utils["to_unix_ms"],
        "StructuredToolResult": SimpleNamespace,
        "StructuredToolResultStatus": SimpleNamespace(NO_DATA="no_data", SUCCESS="success", ERROR="error"),
    }
    wanted = {
        "SECONDS_PER_DAY",
        "DEFAULT_TIME_SPAN_SECONDS",
        "FetchPodLogsParams",
        "timestamp_pattern",
        "StructuredLog",
        "LogResult",
        "TimeFilter",
        "filter_logs",
        "parse_logs",
        "format_logs",
        "add_metadata",
        "format_relative_time",
        "fetch_pod_logs",
        "_parse_kubectl_logs",
    }
    for name in ("logging_utils/logging_api.py", "kubernetes_logs.py"):
        selected = []
        for node in ast.parse(files[name]).body:
            if isinstance(node, ast.ClassDef) and node.name == "KubernetesLogsToolset":
                selected.extend(
                    method
                    for method in node.body
                    if isinstance(method, ast.FunctionDef)
                    and method.name in {"fetch_pod_logs", "_parse_kubectl_logs"}
                )
            elif (
                isinstance(node, (ast.ClassDef, ast.FunctionDef))
                and node.name in wanted
                or isinstance(node, ast.Assign)
                and getattr(node.targets[0], "id", None) in wanted
            ):
                selected.append(node)
        module = ast.Module(body=selected, type_ignores=[])
        exec(compile(module, name, "exec", dont_inherit=True), env)  # noqa: S102 - pinned definitions only
    return SimpleNamespace(**{k: env[k] for k in wanted | {"process_timestamps_to_int"}})


@dataclass(frozen=True)
class Case:
    name: str
    start: int
    end: int
    # Milliseconds relative to a synthetic second. Separate container and application clocks.
    clocks: tuple[tuple[int | None, int], ...]
    returned: tuple[int, ...]
    offset_h: int = 0


SAMPLE = ((581, 581), (612, 612), (799, 799))
CASES = (
    Case("same_second", 500, 830, SAMPLE, ()),
    Case("same_second_plus_08", 500, 830, SAMPLE, (), 8),
    Case("whole_second", 0, 1000, SAMPLE, (0, 1, 2)),
    Case("early_boundary", 500, 830, ((0, 0), (581, 581)), (0,)),
    Case("cross_second", 800, 1600, ((400, 400), (910, 910), (1000, 1000), (1400, 1400)), (0, 1, 2)),
    Case("end_inclusive", 0, 1000, ((1000, 1000), (1001, 1001)), (0,)),
    Case("clock_source", 0, 1000, ((500, 1700), (1700, 500)), (0,)),
    Case("missing_prefix_time", 500, 830, ((None, 590),), (0,)),
)


BASE = datetime.fromisoformat("2025-01-01T00:00:00+00:00")


def _at(ms, offset_h=0):
    instant = BASE + timedelta(milliseconds=ms)
    return (
        instant.astimezone(timezone(timedelta(hours=offset_h)))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _input(case):
    lines = []
    for index, (container, app) in enumerate(case.clocks):
        payload = json.dumps({"index": index, "message": "synthetic event", "timestamp": _at(app)})
        stamp = _at(container) + " " if container is not None else ""
        lines.append("[frontend-synthetic/server] " + stamp + payload)
    return "\n".join(lines)


def run_case(api, case, *, corrected=False):
    params = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name="frontend-synthetic",
        filter="synthetic event",
        start_time=_at(case.start, case.offset_h),
        end_time=_at(case.end, case.offset_h),
        limit=20,
    )
    lines = _input(case)

    def fake_fetch(_params, previous):
        return api._parse_kubectl_logs(None, "" if previous else lines)

    # Run the real merge, parser, filters, display limiter, metadata and empty-result branch.
    result = api.fetch_pod_logs(SimpleNamespace(_fetch_kubectl_logs=fake_fetch), params)
    if result.status == "error":
        raise ValueError(f"upstream call failed in {case.name}")
    ids = tuple(json.loads(line)["index"] for line in result.data.splitlines() if line.startswith("{"))
    matched_row = re.search(r"Matched: ([0-9]+) logs", result.data)
    shown_row = re.search(r"Display: Showing all ([0-9]+)", result.data)
    if not matched_row or not shown_row:
        raise ValueError("upstream metadata missing")
    matched = int(matched_row[1])
    shown = int(shown_row[1])
    expected = case.returned
    if corrected:
        expected = tuple(i for i, (t, _) in enumerate(case.clocks) if t is None or case.start <= t <= case.end)
    status = "success" if expected else "no_data"
    if (ids, matched, shown, result.status) != (expected, len(case.clocks), len(expected), status):
        raise ValueError(f"unexpected pinned behavior in {case.name}")
    start, end = api.filter_logs.__globals__["process_timestamps_to_int"](
        params.start_time, params.end_time, api.DEFAULT_TIME_SPAN_SECONDS
    )
    bounds = [int((v - int(BASE.timestamp())) * 1000) for v in (start, end)]
    requested = [case.start, case.end]
    if bounds != (requested if corrected else [v // 1000 * 1000 for v in requested]):
        raise ValueError("unexpected upstream time precision")
    return {
        "status": result.status,
        "requested_ms": case.end - case.start,
        "effective_bounds_ms": bounds,
        "matched": matched,
        "shown": shown,
        "returned": list(ids),
    }


def reproduce(source, *, compare=False):
    api = _load(source)
    result = {"sha": SHA, "cases": {case.name: run_case(api, case) for case in CASES}}
    if compare:
        install(api.filter_logs.__globals__)
        check_loaded(api)
        result["corrected"] = {case.name: run_case(api, case, corrected=True) for case in CASES}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path, help="Local root containing the three verified upstream files")
    inputs.add_argument("--installed", action="store_true", help="Use the pinned local installation")
    parser.add_argument("--compare", action="store_true", help="also check the opt-in millisecond adapter")
    args = parser.parse_args(argv)
    try:
        result = reproduce(installed_root() if args.installed else args.source, compare=args.compare)
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(
            2, f"Reproduction incomplete ({type(exc).__name__}). Check source hashes and dependencies.\n"
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
