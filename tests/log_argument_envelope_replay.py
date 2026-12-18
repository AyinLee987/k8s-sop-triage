"""Measure nested arguments separately from exact on-the-wire log checks. No raw values in output."""

from __future__ import annotations

import json
import sys
from hashlib import sha256
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_time_pilots as pilots

from scripts import dispatch_comparison
from triage import holmes_io, log_envelope, query_review


def _group(records):
    rows = []
    total = logs = 0
    for total, (messages, calls) in enumerate(records, 1):
        order, before = dispatch_comparison._freeze(messages, static_checks=True)
        requests, replies = holmes_io.completed_tools(messages)
        saved = {c["tool_call_id"]: c for c in calls}
        if (
            len(saved) != len(calls)
            or saved.keys() != requests.keys()
            or len(order) != len(saved)
        ):
            raise ValueError("cannot align tool records")
        for pos, (cid, turn, _) in enumerate(order, 1):
            request, reply = requests[cid], replies[cid]
            fn = request["function"]
            if fn["name"] != "fetch_pod_logs":
                continue
            logs += 1
            kind = log_envelope.classify(query_review._object(fn["arguments"]))
            if not kind:
                continue
            try:
                _, status, _ = pilots.replay._outcome(saved[cid], request, reply)
            except pilots._INVALID:
                status = "unverified"
            rows.append(
                {
                    "trace": total,
                    "turn": turn,
                    "issued": pos,
                    "kind": kind,
                    "warned": before.get(pos, {}).get("category") == "log_envelope",
                    "wire": status,
                    "bound_copy": log_envelope.bound_copy(saved[cid], request, reply),
                }
            )
    return {"traces": total, "logs": logs, "nested": rows}


_MANIFEST = "c38078e8e65f8a0877d447316a0df44385b86fea7d9ddaf8b504a719ad79521a"


def _records():
    # Bind all 24 training traces and the standalone alert before extracting any decisions.
    manifest, expected = sha256(), {}
    for path in (*pilots.replay._paths(), pilots.replay._ALERT):
        digest = sha256(holmes_io.read_payload(path)).digest()
        manifest.update(
            path.relative_to(pilots.ROOT).as_posix().encode("ascii") + b"\0" + digest
        )
        expected[path] = digest
    if len(expected) != 25 or manifest.hexdigest() != _MANIFEST:
        raise ValueError("unexpected learning set or incident")
    for path, digest in expected.items():
        body = holmes_io.read_payload(path)
        if sha256(body).digest() != digest:
            raise ValueError("source changed during replay")
        raw = holmes_io.parse_object(body)
        yield holmes_io.evidence_history(raw), raw["tool_calls"]


def run():
    return {
        "pilot": _group(pilots._tools(raw) for _, raw in pilots._verified()),
        "learning_and_incident": _group(_records()),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, *pilots._INVALID):
        sys.exit("Could not verify the argument copies.")
