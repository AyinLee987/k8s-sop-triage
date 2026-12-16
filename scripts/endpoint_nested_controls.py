"""Check a fixed two-turn EndpointSlice projection and per-member evidence on synthetic slices."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from triage import endpoint_dispatch, endpoint_evidence, holmes_io

# All executable programs are literals. Never execute a planner response.
_FIRST = ".items[] | {s:.metadata.name, hosts:[.endpoints[]?.addresses[]?.ip]}"
_BEFORE = (
    ".items[] | {s:.metadata.name, members:[.endpoints[]? | {a:[.addresses[].ip], ready:.conditions.ready}], "
    "p:[.ports[]? | {name,protocol,port}]}"
)
_AFTER = (
    ".items[] | {s:.metadata.name, members:[.endpoints[]? | {a:[.addresses[]], ready:.conditions.ready}], "
    "p:[.ports[]? | {name,protocol,port}]}"
)
_SCOPE = {"namespace": "boutique", "label_selector": "app=synthetic", "field_selector": None}
_TOOL = "kubernetes_jq_query"
_TARGET = ("http", "TCP", 8080)
_ERROR = "jq expression failed: jq: error (at <stdin>:1): Cannot "
_INDEX = _ERROR + 'index string with string "ip"'
_ITERATE = _ERROR + "iterate over null (null)"


def _require(ok):
    if not ok:
        raise ValueError("unexpected nested projection")


def _params(expr):
    return {**_SCOPE, "kind": "endpointslices", "jq_expr": expr}


def _data(total, rows, error=None):
    return {
        "scope": {**_SCOPE, "resource": "endpointslices", "api_version": "discovery.k8s.io/v1"},
        "total_items_processed": total,
        "matches_found": len(rows),
        "results": rows,
        "stderr": error,
        "notes": [],
    }


def _slice(name, members, ports):
    item = {
        "kind": "EndpointSlice",
        "apiVersion": "discovery.k8s.io/v1",
        "addressType": "IPv4",
        "metadata": {"name": name, "namespace": "boutique", "labels": {"app": "synthetic"}},
        "endpoints": members,
    }
    if ports is not None:
        item["ports"] = ports
    return item


def _cases():
    """Independent expected counts. Each variant changes only the named parts of the fixture."""
    base = {
        "slice_rows": 2,
        "member_rows": 2,
        "addressed_members": 2,
        "address_entries": 2,
        "ready_true": 1,
        "ready_false": 1,
        "ready_addressed": 1,
        "slices_with_ports": 2,
        "joint_rows": 2,
        "joint_ready": 1,
        "target_ready": 1,
        "target_other": 0,
        "target_unresolved": 0,
    }
    http = {"name": "http", "protocol": "TCP", "port": 8080}
    metrics = {"name": "metrics", "protocol": "TCP", "port": 9090}
    member = {"addresses": ["192.0.2.1"], "conditions": {"ready": True}}

    def pair(members=(member,), ports=(http,), peer=False):
        other = {"addresses": ["192.0.2.2"], "conditions": {"ready": peer}}
        return [
            _slice("one", list(members), None if ports is None else list(ports)),
            _slice("two", [other], [metrics]),
        ]

    yield "aligned", pair(), base
    off = {**member, "conditions": {"ready": False}}
    yield "swapped", pair([off], peer=True), dict(base, target_ready=0, target_other=1)
    multi = {**member, "addresses": ["192.0.2.1", "192.0.2.3"]}
    yield "multiple_addresses", pair([multi]), dict(base, address_entries=3)
    yield "missing_addresses", pair([{"conditions": {"ready": True}}]), None
    no_ready = dict(base, ready_addressed=0, joint_ready=0, target_ready=0)
    blank = {**member, "addresses": []}
    yield "split_members", pair([off, blank]), dict(no_ready, member_rows=3, ready_false=2)
    yield "empty_addresses", pair([blank]), dict(no_ready, addressed_members=1, address_entries=1, joint_rows=1)
    yield (
        "empty_members",
        pair([]),
        dict(no_ready, member_rows=1, addressed_members=1, address_entries=1, ready_true=0, joint_rows=1),
    )
    yield "empty_list", [], dict.fromkeys(base, 0)
    for label, condition in (
        ("missing_ready", {}),
        ("numeric_ready", {"ready": 1}),
        ("text_ready", {"ready": "true"}),
    ):
        yield label, pair([{**member, "conditions": condition}]), dict(no_ready, ready_true=0, joint_rows=1)

    unresolved = dict(base, target_ready=0, target_unresolved=1)
    no_ports = dict(unresolved, slices_with_ports=1, joint_rows=1, joint_ready=0)
    yield "missing_ports", pair(ports=None), no_ports
    yield "empty_ports", pair(ports=[]), no_ports
    for key in ("port", "protocol", "name"):
        partial = {k: v for k, v in http.items() if k != key}
        yield "missing_" + key, pair(ports=[partial]), no_ports if key == "port" else unresolved
    other = dict(base, target_ready=0, target_other=1)
    yield "other_protocol", pair(ports=[dict(http, protocol="UDP")]), other
    split = [dict(http, port=9090), dict(metrics, port=8080)]
    yield "split_tuple", pair(ports=split), other


def _projection(items, *, before=False):
    """Compute the exact jq stream, including any fully emitted slices before a later error."""
    rows = []
    for item in items:
        members = []
        for endpoint in item["endpoints"]:
            if "addresses" not in endpoint:
                return _data(len(items), rows, _ITERATE)
            if before and endpoint["addresses"]:
                return _data(len(items), rows, _INDEX)
            members.append({"a": list(endpoint["addresses"]), "ready": endpoint["conditions"].get("ready")})
        ports = [{k: p.get(k) for k in ("name", "protocol", "port")} for p in item.get("ports", [])]
        rows.append({"s": item["metadata"]["name"], "members": members, "p": ports})
    return _data(len(items), rows)


def iter_cases(*, reverse=False):
    """Yield synthetic corrected replies and expected counts without requiring an executable."""
    for label, items, expected in _cases():
        yield (
            label,
            _params(_AFTER),
            _projection(items[::-1] if reverse else items),
            None if expected is None else dict(expected),
        )


def _decode(process, expected):
    _require(process.returncode in (0, 5) and bool(process.stderr) == bool(process.returncode))
    error = "jq expression failed: " + process.stderr.decode("utf8").strip() if process.stderr else None
    rows = [holmes_io.parse_object(line) for line in process.stdout.splitlines()]
    actual = _data(expected["total_items_processed"], rows, error)
    _require(holmes_io._same_json(actual, expected))
    return actual


def _payload(items):
    return (
        json.dumps({"kind": "EndpointSliceList", "apiVersion": "discovery.k8s.io/v1", "items": items}) + "\n"
    ).encode("ascii")


def _offer(first):
    def request(cid, expr):
        fn = {"name": _TOOL, "arguments": json.dumps(_params(expr))}
        return {"role": "assistant", "tool_calls": [{"id": cid, "type": "function", "function": fn}]}

    meta = {"tool_name": _TOOL, "tool_call_id": "one"}
    text = (
        f"Params used for the tool call: {json.dumps(_params(_FIRST))}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}{json.dumps(first)}"
    )
    reply = {"role": "tool", "tool_call_id": "one", "name": _TOOL, "content": text}
    prefix = [request("one", _FIRST), reply, request("two", _BEFORE)]
    (offer,) = endpoint_dispatch.plan(prefix, {"one": 1, "two": 2})
    _require(offer.call == 2 and offer.status == "offer" and offer.expression == _AFTER)


def _verify(data, expected):
    found = endpoint_evidence.summarize(_params(_AFTER), data, target=_TARGET)
    _require(holmes_io._same_json(found, expected))
    return {"verified": 0} if found is None else {"verified": 1, **found}


def experiment(run):
    _, baseline, _ = next(_cases())
    first = _decode(run(_FIRST, _payload(baseline)), _data(2, [], _INDEX))
    _offer(first)
    totals, results = Counter(), {}
    for reverse in (False, True):
        for label, items, expected in _cases():
            if reverse:
                items.reverse()
            payload = _payload(items)
            before = _decode(run(_BEFORE, payload), _projection(items, before=True))
            after = _decode(run(_AFTER, payload), _projection(items))
            _require(endpoint_evidence.summarize(_params(_BEFORE), before, target=_TARGET) is None)
            counts = _verify(after, expected)
            if reverse:
                _require(counts == results[label])
            else:
                results[label] = counts
            totals["pairs"] += 1
            totals["before_errors"] += int(bool(before["stderr"]))
            totals["after_errors"] += int(bool(after["stderr"]))
            totals["after_nonempty"] += int(bool(after["results"]))
            totals["after_partial_rejected"] += int(bool(after["stderr"] and after["results"]))
            totals["after_verified_nonempty"] += int(bool(after["results"] and counts["verified"]))
            totals["after_joint_ready"] += int(bool(counts.get("joint_ready")))
            totals["after_target_ready"] += int(bool(counts.get("target_ready")))
    return {"version": 1, "orders": 2, "cases": len(results), "counts": dict(totals), "by_case": results}


def reproduce(path):
    with controls._verified_jq(path) as run:
        return experiment(run)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(args.jq)
        text = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(text)
    except Exception:  # noqa: BLE001 - discard the raw jq and fixture details
        cli.exit(2, "Cannot verify the nested controls or write the report.\n")
    print(json.dumps(report["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
