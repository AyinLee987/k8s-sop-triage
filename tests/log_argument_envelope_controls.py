"""Measure pinned fetch_pod_logs dispatch with extra or nested arguments.

Both retry branches see only the first call's client history. A read counts
entry to the synthetic backend, without running kubectl or fetching logs.
"""

import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_arguments_repro as upstream


def reproduce(source):
    api = upstream.load(source)
    executor = api.invoke.__self__.tool_executor
    toolset = executor.get_tool_by_name("fetch_pod_logs")._toolset
    original = toolset.fetch_pod_logs
    flat = {
        "namespace": "boutique",
        "pod_name": "frontend-synthetic",
        "start_time": "2026-01-01T10:00:00Z",
        "end_time": "2026-01-01T10:01:00Z",
        "limit": 12,
        "filter": "error",
        "exclude_filter": None,
    }
    other = {**flat, "pod_name": "worker-synthetic", "filter": "warning", "limit": 19}
    variants = {
        "same_seven": flat,
        "extra_same_json": {**flat, "arguments": json.dumps(flat)},
        "extra_conflicting_json": {**flat, "arguments": json.dumps(other)},
        "extra_dict": {**flat, "arguments": other},
        "nested_json_only": {"arguments": json.dumps(flat)},
        "nested_dict_only": {"arguments": flat},
    }

    def step(sent, stage, history, expected_status):
        observed = []

        def capture(params):
            observed.append(params.model_dump())
            return original(params)

        saved = flat if "namespace" in sent else sent
        with patch.object(toolset, "fetch_pod_logs", capture):
            result = upstream._step(api, json.dumps(sent), stage, history, saved)
        if (
            result["status"] != expected_status
            or result["warnings"]
            or result["backend_calls"] != len(observed)
            or observed != ([flat] if expected_status == "reached_backend" else [])
        ):
            raise ValueError("unexpected dispatch or backend arguments")
        return {
            "status": result["status"],
            "sent_fields": len(sent),
            "saved_fields": result["params"],
            "backend_calls": len(observed),
            "backend_params": "outer_seven" if observed else "none",
        }

    cases = {}
    for name, sent in variants.items():
        history = []
        nested_only = "namespace" not in sent
        extra = not nested_only and "arguments" in sent
        first = "missing_namespace" if nested_only else "reached_backend"
        same = "reached_backend" if extra else "repeat_blocked"
        plain = "reached_backend" if nested_only else "repeat_blocked"
        initial = step(sent, "before", history, first)
        saved = sent if nested_only else flat
        if len(history) != 1 or history[0]["result"]["params"] != saved:
            raise ValueError("unexpected first dispatch history")
        cases[name] = {
            "initial": initial,
            "same_retry": step(sent, "same", history, same),
            "flat_retry": step(flat, "flat", history, plain),
        }
    reads = sum(r["backend_calls"] for row in cases.values() for r in row.values())
    return {"cases": cases, "backend_calls": reads}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = reproduce(args.source)
    except (ValueError, OSError, ImportError, TypeError, KeyError, AttributeError):
        # Upstream validation errors can include the request or a call identifier.
        parser.exit(2, "Cannot verify the log argument controls.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
