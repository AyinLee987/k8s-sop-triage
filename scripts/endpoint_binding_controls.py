"""Follow a generated slice binding through pinned jq and Holmes using built-in fixtures only."""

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
from triage import endpoint_repair, holmes_io, tool_followup


def _require(ok):
    if not ok:
        raise ValueError("unexpected binding control")


def _record(api, run, template, fixture):
    """Run only a built-in template and its locally derived edit, never an expression from a reply."""
    error = "jq_index" if template.bad_address else "jq_iterate"
    payload = (json.dumps(fixture) + "\n").encode("ascii")
    revised = endpoint_repair._rewrite(template.text)
    _require(revised and revised != template.text)
    messages, history = [], []

    def call(number, program):
        def backend(given):
            _require(holmes_io._same_json(given, dispatch._params(program)))
            process = run(program, payload)
            if number == 1:
                _require(controls._diagnostic(process) == error)
                diagnostic = "jq expression failed: " + process.stderr.decode("utf8").strip()
                rows = []
            else:
                diagnostic = None
                rows = oracle._read(process)
                oracle._verify(rows, oracle._expected(fixture, template))
            return {
                "scope": {**dispatch._SCOPE, "api_version": "discovery.k8s.io/v1", "resource": dispatch._KIND},
                "matches_found": len(rows),
                "total_items_processed": len(fixture["items"]),
                "results": rows,
                "stderr": diagnostic,
                "notes": [],
            }

        request = dispatch._request(number, program)
        reply, client = dispatch._dispatch(api, backend, request, history)
        messages.extend([dispatch._assistant(request), reply])
        history.append(client)

    call(1, template.text)
    call(2, revised)
    answer = '{"root_causes":[]}'
    messages.append({"role": "assistant", "content": answer})
    return {"messages": messages, "tool_calls": history, "result": answer, "num_llm_calls": 3}


def experiment(api, run):
    counts = Counter()
    for template in oracle._templates():
        if template.ports == "parent" or not (template.bad_address or template.ports == "fields"):
            continue
        counts["templates"] += 1
        for reverse, populated in product((False, True), repeat=2):
            fixture = oracle._fixture(reverse)
            if populated:
                fixture["items"] = [s for s in fixture["items"] if s.get("ports")]
            raw = _record(api, run, template, fixture)
            view = tool_followup.audit(raw)
            _require(view["state"] == "ready" and len(view["rows"]) == 1)
            row = view["rows"][0]
            expected = "exact" if populated else "partial"
            _require(row["call"] == 1 and row["status"] == expected and len(row["followups"]) == 1)
            later = row["followups"][0]
            _require((later["call"], later["turn"], later["visible_from"]) == (2, 2, 3))
            _require(
                later["exact"] and later["fields"] == (["addresses", "ports"] if populated else ["addresses"])
            )
            counts[expected] += 1
            counts["requests"] += len(raw["tool_calls"])
            counts["cases"] += 1
    _require(counts == Counter(templates=14, cases=56, requests=112, exact=28, partial=28))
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
    except Exception:  # noqa: BLE001 - upstream errors may contain arguments
        cli.exit(2, "Cannot verify the pinned tools, synthetic binding controls or output file.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
