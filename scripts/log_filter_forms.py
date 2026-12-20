"""Replay equivalent optional log filters through the pinned dispatcher and both follow-up checks."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift, log_arguments_repro, log_window_repro
from triage import decision_drift, drift_log_followup, holmes_io, log_preview
from triage.redecision import require

_BASE = {
    "namespace": "boutique",
    "pod_name": "frontend-7a9cf-29cxs",
    "limit": 37,
    "start_time": "2026-02-01T12:07:00Z",
    "end_time": "2026-02-01T12:12:00Z",
}
_PAIR = {"filter": "null", "exclude_filter": "null"}
_ROWS = ((6, "early null"), (8, "A null"), (9, "B example"), (10, "C Null"), (13, "late example"))
_TARGETS = {
    "all": ({}, ["A null", "B example", "C Null"]),
    "include": ({"filter": "null"}, ["A null", "C Null"]),
    "exclude": ({"exclude_filter": "null"}, ["B example"]),
}


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 2, 1, 12, 15, tzinfo=UTC).astimezone(tz)


def _forms():
    for name, default in (
        ("omitted", {}),
        ("json_null", dict.fromkeys(_PAIR)),
        ("blank", dict.fromkeys(_PAIR, "")),
    ):
        for target, (literal, expected) in _TARGETS.items():
            yield name, target, _BASE | default | literal, expected


def _call(api, params, cid):
    fn = {"name": "fetch_pod_logs", "arguments": json.dumps(params)}
    req = SimpleNamespace(id=cid, function=SimpleNamespace(**fn))
    span = SimpleNamespace(
        start_span=lambda **kw: nullcontext(SimpleNamespace(log=log_arguments_repro._ignore))
    )
    # Each branch is independent. No claim about repeated-call equivalence.
    call = api.invoke(req, [], trace_span=span)
    message = {"role": "assistant", "tool_calls": [{"id": cid, "function": fn}]}
    return message, call.to_llm_message(), call.result, call.to_client_dict()


def fixture(source, argument_source=None, *, rows=_ROWS, clock=_Clock, container_lines=None, precise=False):
    api = log_arguments_repro.load(argument_source or source)
    logs = log_window_repro._load(source)
    if precise:
        from triage import log_precision

        log_precision.install(logs.filter_logs.__globals__)
    lines = (
        container_lines
        if container_lines is not None
        else "\n".join(
            f"[{_BASE['pod_name']}/server] 2026-02-01T12:{minute:02d}:06Z {msg}" for minute, msg in rows
        )
    )

    def read(_params, previous):
        return logs._parse_kubectl_logs(None, "" if previous else lines)

    def fetch(params):
        # The invalid time is intentional. Suppress only its traceback in the isolated fixture.
        with (
            patch.dict(
                logs.fetch_pod_logs.__globals__,
                datetime=clock,
                logging=SimpleNamespace(exception=log_arguments_repro._ignore),
            ),
            patch.dict(
                logs.process_timestamps_to_int.__globals__,
                time=SimpleNamespace(time=lambda: clock.now(UTC).timestamp()),
            ),
        ):
            result = logs.fetch_pod_logs(SimpleNamespace(_fetch_kubectl_logs=read), params)
        return api.structured_type(**vars(result))

    # Only replace the local stub backend, not the dispatcher or serializer.
    api.invoke.__self__.tool_executor.get_tool_by_name("fetch_pod_logs")._toolset.fetch_pod_logs = fetch
    return api


def reproduce(source, argument_source=None):
    api = fixture(source, argument_source)
    start, empty, original, _ = _call(api, _BASE | _PAIR, "first")
    require(original.status.value == "no_data")
    bad_time, error, failure, failure_entry = _call(api, _BASE | {"end_time": "null"}, "bad-time")
    require(
        failure.status.value == "error"
        and failure.error == "Error fetching logs: Unknown string format: null"
    )
    forms = {}
    for form, target, params, expected in _forms():
        draft, reply, result, saved = _call(api, params, "next")
        require(result.status.value == "success")
        require(holmes_io._same_json(result.params, dict.fromkeys(_PAIR) | params))
        raw = log_preview.split_output(result.data)[0].strip().splitlines()
        require(raw == expected)
        for first, receipt in ((start, empty), (bad_time, error)):
            history = [first, receipt, draft, reply, {"role": "assistant", "content": "done"}]
            before = holmes_io.parse_json(json.dumps(history))
            report = decision_drift.locate(history, compacted=False)
            require(report and report["last"] == "answer")
            if first is start:
                [check] = report["filter_checks"]
                require(check["first_query"] == check["first_rows"] == [2])
                observed = check["later"][0]["page"]
                require(observed["shown"] == len(expected))
                hits = 0 if target == "exclude" else 2
                require(observed["original_hits"] == hits)
                require(check["first_match"] == ([2] if hits else []))
            else:
                [page] = drift_log_followup.trace(history, report["time_checks"])
                require(page["issued"] == 2 and page["first_rows"] and page["shown"] == len(expected))
                require(page["test"] == "no_condition" and not page["first_text"] and "hits" not in page)
                # The public handoff additionally needs both independent client receipts.
                record = {"messages": history, "tool_calls": [saved, failure_entry], "result": "done"}
                links = incident_drift._links(record, decision_drift.verified_actions(report))
                require(holmes_io._same_json(links, [{**page, "archive": 1}]))
            require(holmes_io._same_json(history, before))
        forms.setdefault(form, {})[target] = len(expected)
    return {"sha": log_window_repro.SHA, "synthetic": True, "verified_rows": forms}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--argument-source", type=Path, help="Separate pinned dispatcher source, if needed")
    args = parser.parse_args()
    print(json.dumps(reproduce(args.source, args.argument_source), sort_keys=True))
