"""Compare broad and per-field EndpointSlice evidence with synthetic pinned Holmes and jq calls."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from scripts import endpoint_dispatch_repro as dispatch
from scripts import endpoint_repair_controls as oracle
from scripts import log_arguments_repro as upstream
from triage import endpoint_groups, holmes_io

_NUMBER, _NAME, _TRANSPORT, _APP = _FIELDS = ("port_number", "port_name", "protocol", "app_protocol")
# Fixed projections and independent Python expectations. Never run a proposed edit or a receipt.
_VIEWS = {
    _NUMBER: (".port", lambda p: p["port"]),
    _NAME: ("{name}", lambda p: {"name": p["name"]}),
    _TRANSPORT: ("{protocol}", lambda p: {"protocol": p["protocol"]}),
    _APP: ("{appProtocol}", lambda p: {"appProtocol": p["appProtocol"]}),
    "all": ("{name,port,protocol,appProtocol}", lambda p: p),
    "decoy": ("{port,protocol:.appProtocol}", lambda p: {"port": p["port"], "protocol": p["appProtocol"]}),
    "rotated": (
        "{protocol:.name,port:.protocol,name:.port,appProtocol}",
        lambda p: {"protocol": p["name"], "port": p["protocol"], "name": p["port"], "appProtocol": p["appProtocol"]},
    ),
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected port field control")


def _cases():
    # Requested projection, nullable input, first broad match, then (reply, proven fields) per call.
    for need, page in product(_FIELDS, repeat=2):
        yield need, None, [2] if page == _NUMBER else [], [(page, (need,) if page == need else ())]
    yield _TRANSPORT, None, [2], [("decoy", ())]
    yield _APP, None, [2], [("decoy", (_APP,))]
    yield "all", None, [2], [(field, (field,)) for field in _FIELDS]
    yield "all", None, [2], [(_NUMBER, (_NUMBER,)), ("rotated", _FIELDS)]
    yield "all", None, [2], [("bound", _FIELDS)]
    yield _TRANSPORT, None, [], [("bound", (_TRANSPORT,))]
    for key, field in zip(("port", "name", "protocol", "appProtocol"), _FIELDS, strict=True):
        remaining = tuple(f for f in _FIELDS if f != field)
        for page in ("rotated", "bound"):
            yield "all", key, [] if field == _NUMBER else [2], [(page, remaining)]


def _record(api, run, need, nullable, pages):
    fixture, _, _ = controls._fixtures()
    for item, protocol in zip(fixture["items"], ("TCP", "UDP"), strict=True):
        for port in item["ports"]:
            # Even a plausible transport value is not evidence when copied from .appProtocol.
            port.update(protocol=protocol, appProtocol="TCP")
    if nullable:
        fixture["items"][-1]["ports"][0][nullable] = None
    payload = (json.dumps(fixture) + "\n").encode("ascii")
    messages, history = [], []

    def call(program, expected):
        def backend(given):
            _require(holmes_io._same_json(given, dispatch._params(program)))
            process = run(program, payload)
            if expected is None:
                _require(controls._diagnostic(process) == "jq_iterate")
                error = "jq expression failed: " + process.stderr.decode("utf8").strip()
                rows = []
            else:
                rows = oracle._read(process)
                oracle._verify(rows, expected)
                error = None
            return {
                "scope": {**dispatch._SCOPE, "api_version": "discovery.k8s.io/v1", "resource": dispatch._KIND},
                "matches_found": len(rows),
                "total_items_processed": len(fixture["items"]),
                "results": rows,
                "stderr": error,
                "notes": [],
            }

        request = dispatch._request(len(history) + 1, program)
        reply, client = dispatch._dispatch(api, backend, request, history)
        messages.extend([dispatch._assistant(request), reply])
        history.append(client)

    call(".items[] | {e:[.endpoints[]? | {p:[.ports[] | " + _VIEWS[need][0] + "]}]}", None)
    for page, _ in pages:
        view, project = _VIEWS[need if page == "bound" else page]
        rows = []
        for item in fixture["items"]:
            row = {"p": [project(p) for p in item["ports"]]}
            rows.append({"e": [row for _ in item["endpoints"]]} if page == "bound" else row)
        if page == "bound":
            program = (
                ".items[] | . as $slice | {e:[.endpoints[]? | {p:if $slice.ports == null then null else "
                "[$slice.ports[] | " + view + "] end}]}"
            )
        else:
            program = ".items[] | {p:[.ports[]? | " + view + "]}"
        call(program, rows)
    answer = '{"root_causes":[]}'
    messages.append({"role": "assistant", "content": answer})
    return {"messages": messages, "tool_calls": history, "result": answer, "num_llm_calls": len(history) + 1}


def _group(raw, detailed):
    view = endpoint_groups.inspect(raw, detailed=detailed)
    _require(view["state"] == "ready" and len(view["groups"]) == 1)
    group = view["groups"][0]
    _require(group["errors"] == [{"call": 1, "turn": 1, "visible_from": 2}])
    return group


def experiment(api, run):
    counts = Counter()
    for need, nullable, broad, pages in _cases():
        raw = _record(api, run, need, nullable, pages)
        legacy = _group(raw, False)
        _require(legacy["targets"] == ["ports"] and legacy["first_full"] == broad)
        group = _group(raw, True)
        targets = _FIELDS if need == "all" else (need,)
        expected = [
            (n, list(fields), [f for f in targets if f not in fields])
            for n, (_, fields) in enumerate(pages, 2) if fields
        ]
        _require(group["targets"] == list(targets))
        _require([(p["call"], p["fields"], p["missing"]) for p in group["pages"]] == expected)
        first = [n for n, _, missing in expected if not missing][:1]
        coverage = "single_page" if first else "partial" if expected else "none"
        _require(group["first_full"] == first and group["coverage"] == coverage)
        counts["cases"] += 1
        counts["requests"] += len(raw["tool_calls"])
        counts[coverage] += 1
        counts["broad_only"] += bool(broad and not first)
        counts["detailed_only"] += bool(first and not broad)
        counts["first_full_changed"] += bool(broad and first and broad != first)
    _require(counts["broad_only"] and counts["detailed_only"])
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": upstream.SHA,
        "jq_version": controls._VERSION,
        "summary": dict(counts),
    }


def reproduce(source, jq):
    api = upstream.load(source)
    with controls._verified_jq(jq) as run:
        return experiment(api, run)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = reproduce(args.source, args.jq)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except Exception:  # noqa: BLE001 - upstream messages may contain arguments
        cli.exit(2, "Cannot verify the pinned tools, synthetic port controls or output file.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
