"""Measure reply duplication and stale evidence with pinned Holmes and synthetic slice updates.

One closed question: do the ready, addressed members on the selected slices
all advertise the specified (name, transport, number) at the second snapshot?
No inference about Service targetPort resolution, availability or root cause.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from scripts import endpoint_dispatch_repro as dispatch
from scripts import endpoint_repair_controls as oracle
from scripts import log_arguments_repro as upstream
from triage import (
    endpoint_evidence,
    endpoint_slice_preview,
    holmes_io,
    tool_coach,
    tool_retry_context,
)

_TARGET = ("grpc", "TCP", 7070)
_SERVICE = "kubernetes.io/service-name"
_PREFIX = '.items[] | select(.metadata.labels["kubernetes.io/service-name"]=="demo-cart") | '
_MEMBERS = "e:[.endpoints[]? | {a:.addresses,r:.conditions.ready}]"
_PORTS = "[.ports[] | {name,protocol,port}]"
_FAILED = _PREFIX + "{s:.metadata.name,e:[.endpoints[]? | {a:.addresses,r:.conditions.ready,p:" + _PORTS + "}]}"
_REPAIRED = _PREFIX + (
    ". as $slice | {s:.metadata.name,e:[.endpoints[]? | {a:.addresses,r:.conditions.ready,"
    "p:if $slice.ports == null then null else [$slice.ports[] | {name,protocol,port}] end}]}"
)
_FLAT = _PREFIX + "{s:.metadata.name," + _MEMBERS + ",p:" + _PORTS + "}"
_GUARDED = (
    _PREFIX + "{s:.metadata.name," + _MEMBERS + ",p:if (.ports == null) then (null) else " + _PORTS + " end}"
)
_OLD = {
    "raw": _PREFIX + "{s:.metadata.name," + _MEMBERS + ",p:.ports}",
    "partial": _PREFIX + "{s:.metadata.name," + _MEMBERS + ",p:[.ports[]? | {name,port}]}",
    "same": _FLAT,
}
# State at observation, state at error and refresh. Deterministic contrasts,
# not a sampling distribution over service failures.
_CASES = (
    ("ok", "ok"),
    ("wrong", "wrong"),
    ("ok", "wrong"),
    ("wrong", "ok"),
    ("ok", "transport"),
    ("transport", "ok"),
    ("ok", "unready"),
    ("unready", "ok"),
    ("hidden", "hidden"),
    ("hidden", "wrong"),
    ("wrong", "hidden"),
    ("none", "none"),
)
_SIZES = (1, 8, 32)
_TRUTH = {
    "ok": "match",
    "wrong": "different",
    "transport": "different",
    "hidden": "match",
    "unready": "unknown",
    "none": "unknown",
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected slice refresh control")


def _snapshot(state, n):
    _require(state in _TRUTH and n in _SIZES)
    doc, _, _ = controls._fixtures()
    items = doc["items"]
    items.insert(1, deepcopy(items[0]))
    for i, s in enumerate(items):
        s["metadata"] = {"name": f"demo-{i}", "labels": {_SERVICE: "other" if i == 1 else "demo-cart"}}
        mismatch = i == 1 or (i == 2 and state in ("wrong", "hidden"))
        transport = "UDP" if i == 2 and state == "transport" else "TCP"
        s["ports"] = [
            {"name": "grpc", "protocol": transport, "port": 7071 if mismatch else 7070},
            {"name": "metrics", "protocol": "TCP", "port": 7070 if mismatch else 9090},
        ]
        # Keep the number elsewhere on purpose: a numeric hit is not a named port match.
        ready = state not in ("unready", "none") and not (i == 2 and state == "hidden")
        s["endpoints"] = [
            {
                "addresses": [f"192.0.{i + 2}.{j + 1}" if i != 2 else f"2001:db8::{j + 1:x}"],
                "conditions": {"ready": ready if state != "none" else None},
            }
            for j in range(n)
        ]
    return doc


def _expected(document, program):
    rows = []
    for item in document["items"]:
        if item["metadata"]["labels"][_SERVICE] != "demo-cart":
            continue
        ports = item.get("ports")
        if program == _OLD["partial"]:
            ports = [{"name": p["name"], "port": p["port"]} for p in ports]
        members = []
        for m in item["endpoints"]:
            row = {"a": m["addresses"], "r": m["conditions"]["ready"]}
            if program == _REPAIRED:
                row["p"] = ports
            members.append(row)
        result = {"s": item["metadata"]["name"], "e": members}
        if program != _REPAIRED:
            result["p"] = ports
        rows.append(result)
    return rows


def _send(api, run, history, document, program, *, blocked=False):
    _require(program in (_FAILED, _REPAIRED, _GUARDED, *_OLD.values()))

    def backend(given):
        _require(holmes_io._same_json(given, dispatch._params(program)))
        result = run(program, (json.dumps(document) + "\n").encode("ascii"))
        if program == _FAILED:
            _require(controls._diagnostic(result) == "jq_iterate" and not result.stdout)
            rows = []
            error = "jq expression failed: " + result.stderr.decode("utf8").strip()
        else:
            rows = oracle._read(result)
            oracle._verify(rows, _expected(document, program))
            error = None
        return {
            "scope": {**dispatch._SCOPE, "api_version": "discovery.k8s.io/v1", "resource": dispatch._KIND},
            "matches_found": len(rows),
            "total_items_processed": len(document["items"]),
            "results": rows,
            "stderr": error,
            "notes": [],
        }

    request = dispatch._request(len(history) + 1, program)
    message, client = dispatch._dispatch(api, backend, request, history, blocked=blocked)
    return [dispatch._assistant(request), message], client


def _answer(client):
    """Decode only the verified fixture programs. Never pair different replies."""
    params = client["result"]["params"]
    body = holmes_io.parse_object(client["result"]["data"])
    if holmes_io._same_json(params, dispatch._params(_REPAIRED)):
        # For the comparison only, invert the known redundant projection
        # inside each nonempty slice. Do not use a neighboring slice's ports.
        for row in body["results"]:
            members = row["e"]
            # If there is no member, no value was visible in the nested
            # layout. None records lack of evidence, not a claim on ports.
            ports = members[0]["p"] if members else None
            for m in members:
                oracle._verify(m.pop("p"), ports)
            row["p"] = ports
        params = dispatch._params(_FLAT)
    _require(any(holmes_io._same_json(params, dispatch._params(p)) for p in (*_OLD.values(), _GUARDED)))
    view = endpoint_evidence.summarize(params, body, target=_TARGET)
    _require(view and view["slice_rows"] == 2 and view["addressed_members"] == view["member_rows"])
    if not view["ready_addressed"] or view["target_unresolved"]:
        return "unknown"
    return "different" if view["target_other"] else "match"


def _observation(api, run, history, doc, program):
    messages, client = _send(api, run, history, doc, program)
    return _answer(client), len(messages[-1]["content"].encode("utf8"))


def _check_preview(messages, *, collision, route):
    """Freeze before refresh. No bytes from a proposal are passed to jq."""
    before = deepcopy(messages)
    (choice,) = endpoint_slice_preview.at_decision(messages)
    _require(holmes_io._same_json(messages, before))
    _require(choice.summary["issued"] == len(messages) // 2)
    if collision:
        _require(choice.params is None and choice.summary["decision"] == "already_issued")
    else:
        _require(choice.summary["decision"] == "preview" and choice.summary["first_check"] == route)
        _require(holmes_io._same_json(choice.params, dispatch._params(_GUARDED)))


def _trial(api, run, *, earlier, current, size, source, preview=False):
    old = _OLD[source]
    doc = _snapshot(current, size)
    first, prior = _send(api, run, [], _snapshot(earlier, size), old)
    second, failure = _send(api, run, [prior], doc, _FAILED)
    messages = first + second
    # Freeze the review before either alternate action. Validate the
    # proposed edit but only execute the constant program above.
    before = deepcopy(messages)
    (advice,) = tool_coach.advise(messages)
    _require(holmes_io._same_json(advice.params, dispatch._params(_REPAIRED)))
    (issue,) = tool_retry_context.at_decision(messages).values()
    _require(holmes_io._same_json(before, messages))
    (page,) = issue["field_pages"]
    complete = not page["missing"]
    _require(page["issued"] == 1 and page["visible_from"] == 2 and complete == (source != "partial"))
    _require(issue["route"] == ("inspect_fields" if complete else "check_missing"))
    _require(page["missing"] == ([] if complete else ["protocol"]))
    observed = _answer(prior)
    _require(observed == (_TRUTH[earlier] if complete else "unknown"))
    collision = old == _FLAT
    if preview:
        _check_preview(messages, collision=collision, route=issue["route"])
    history = [prior, failure]
    repaired = _observation(api, run, deepcopy(history), doc, _REPAIRED)
    # A blocked repeat is a separate negative control. Do not charge
    # an extra call to any policy; they all receive the same two replies.
    if collision:
        _send(api, run, deepcopy(history), doc, _FLAT, blocked=True)
        fresh = repaired
    else:
        fresh = _observation(api, run, deepcopy(history), doc, _GUARDED if preview else _FLAT)
    _require(repaired[0] == fresh[0] == _TRUTH[current])
    return {
        "repair": repaired,
        "reuse": (observed, 0) if complete else repaired,
        "slice": fresh,
    }, collision


def _score(stats, truth, result):
    answer, n = result
    stats["cases"] += 1
    stats["reads"] += int(n > 0)
    stats["bytes"] += n
    stats["peak_bytes"] = max(stats["peak_bytes"], n)
    stats["correct"] += int(answer == truth and truth != "unknown")
    stats["wrong"] += int(answer != truth and truth != "unknown" and answer != "unknown")
    stats["missed_difference"] += int(answer == "match" and truth == "different")
    stats["false_difference"] += int(answer == "different" and truth == "match")
    stats["missed"] += int(answer == "unknown" and truth != "unknown")
    stats["unsupported"] += int(answer != "unknown" and truth == "unknown")
    stats["held"] += int(answer == truth == "unknown")


def _boundaries(api, run):
    """An empty slice still has a parent row, even when no child can display its ports."""
    stats = Counter()
    for state, field in product(("empty", "unready", "ready"), ("absent", "null", "empty", "ports")):
        doc = _snapshot("wrong", 1)
        second = doc["items"][2]
        if state == "empty":
            second["endpoints"] = []
        elif state == "unready":
            second["endpoints"][0]["conditions"]["ready"] = False
        if field == "absent":
            del second["ports"]
        elif field == "null":
            second["ports"] = None
        elif field == "empty":
            second["ports"] = []
        first, failure = _send(api, run, [], doc, _FAILED)
        _check_preview(first, collision=False, route="review_preview")
        _, nested = _send(api, run, [deepcopy(failure)], doc, _REPAIRED)
        _, flat = _send(api, run, [deepcopy(failure)], doc, _GUARDED)
        expected = "match" if state != "ready" else "different" if field == "ports" else "unknown"
        _require(_answer(nested) == _answer(flat) == expected)
        a, b = (holmes_io.parse_object(c["result"]["data"])["results"][1] for c in (nested, flat))
        _require("p" in b and "p" not in a)
        oracle._verify(b["p"], second.get("ports"))
        if state == "empty":
            _require(not a["e"] and not b["e"])
            stats["no_child"] += 1
        stats["null" if b["p"] is None else "listed" if b["p"] else "empty"] += 1
        stats[expected] += 1
        stats.update(cases=1, requests=3)
    return dict(stats)


def experiment(api, run, *, preview=False):
    totals = {key: Counter() for key in ("repair", "reuse", "slice")}
    by_size = {size: Counter() for size in _SIZES}
    dispatches = Counter()
    for (old, new), n, kind in product(_CASES, _SIZES, _OLD):
        results, blocked = _trial(api, run, earlier=old, current=new, size=n, source=kind, preview=preview)
        dispatches.update(shared=2, repair=1, slice=int(not blocked), refused_controls=int(blocked))
        for name, result in results.items():
            _score(totals[name], _TRUTH[new], result)
            by_size[n][name] += result[1]
    return {
        "version": 2 if preview else 1,
        **({"guarded_preview": True, "boundaries": _boundaries(api, run)} if preview else {}),
        "synthetic": True,
        "model_calls": 0,
        "jq_version": controls._VERSION,
        "holmes_commit": upstream.SHA,
        "dispatches": dict(dispatches),
        "summary": {k: dict(v) for k, v in totals.items()},
        "followup_utf8_bytes_by_members_per_slice": {str(k): dict(v) for k, v in by_size.items()},
    }


def reproduce(source, jq, *, preview=False):
    api = upstream.load(source)
    with controls._verified_jq(jq) as run:
        return experiment(api, run, preview=preview)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--preview", action="store_true", help="verify guarded preview and empty-slice controls")
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = reproduce(args.source, args.jq, preview=args.preview)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except Exception:  # noqa: BLE001 - upstream messages may contain arguments
        cli.exit(2, "Cannot verify the pinned tools, synthetic slice refresh controls or output file.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
