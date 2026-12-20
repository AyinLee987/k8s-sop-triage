"""Check actual pinned Holmes query and dispatcher output. Synthetic pages, no models or cluster."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from scripts import endpoint_joint_controls as lab
from scripts import endpoint_joint_sizes as layouts
from scripts import paged_query_controls as paged
from scripts import query_argument_controls as runner
from triage import endpoint_progress, endpoint_slice_preview, holmes_io, tool_coach
from triage.redecision import require

_URL = "/apis/discovery.k8s.io/v1/namespaces/boutique/endpointslices?limit=500"


def _dispatch(api, folder, template, obj, expr, arm, history):
    """Choose a fixed expression here. No message, proposal or input file supplies the program."""
    require(expr in lab.TEMPLATES)
    programs = {
        "original": expr,
        "address": expr.replace(".ip]", "]"),
        "member": layouts.MEMBER[expr],
        "slice": layouts.SLICE[expr],
    }
    fixed = lab.params(programs[arm])
    bodies = []

    def invoke(params):
        require(holmes_io._same_json(params, runner._compact(fixed)))
        raw, calls = paged._capture(folder, template, fixed, _URL, [obj["items"]])
        require(calls == 1)
        data = holmes_io.parse_object(raw)
        require(data["scope"] == lab.SCOPE and not data["notes"])
        if arm == "original":
            require('Cannot index string with string "ip"' in data["stderr"])
            require(data["matches_found"] == data["total_items_processed"] == 0 and data["results"] == [])
        else:
            require(data["stderr"] is None)
            require(data["matches_found"] == data["total_items_processed"] == len(data["results"]) == 2)
        bodies.append(data["results"])
        return raw

    req, reply, client = paged.dispatch(
        api, fixed, invoke, history=deepcopy(history), call_id=f"synthetic-{1 + len(history)}"
    )
    (rows,) = bodies
    return [{"role": "assistant", "tool_calls": [req]}, reply], client, rows


def trial(api, folder, template, expr, obj, *, check_address=True):
    prefix, original, _ = _dispatch(api, folder, template, obj, expr, "original", [])
    before = deepcopy(prefix)
    (old,) = tool_coach.advise(prefix)
    (new,) = endpoint_slice_preview.joint_at_decision(prefix)
    require(old.params == lab.params(layouts.MEMBER[expr]))
    require(new.params == lab.params(layouts.SLICE[expr]))
    (failed,) = endpoint_progress.at_decision(prefix)
    require(failed["coverage"] == "none" and failed["new_errors"] == [1] and not failed["pages"])
    want = list(lab.targets(expr))
    require(failed["targets"] == want and before == prefix)
    results, measures = {}, {}
    for arm in (["address"] if check_address else []) + ["member", "slice"]:
        follow, _, rows = _dispatch(api, folder, template, obj, expr, arm, [original])
        messages = prefix + follow
        require(not endpoint_slice_preview.joint_at_decision(messages))
        (group,) = endpoint_progress.at_decision(messages)
        require(group["targets"] == want and group["new_pages"] == [2])
        (page,) = group["pages"]
        require(page["issued"] == 2 and page["turn"] == 2 and page["visible_from"] == 3)
        complete = group["coverage"] == "single_page"
        require(complete or group["coverage"] == "partial")
        require(page["fields"] == (want if complete else ["addresses"]))
        require(group["first_full"] == ([2] if complete else []))
        results[arm] = rows
        measures[arm] = (complete, len(follow[-1]["content"].encode("utf8")))
    layouts.verify(expr, obj, results["member"], results["slice"])
    require(before == prefix)
    return measures


def run(source, jq):
    api = paged.upstream.load(source)
    template = runner._templates(source)["jq"]
    counts, bins = Counter(), {}
    # Contrast raw stdout with the failure envelope checked on every first dispatch.
    with lab.endpoint_controls._verified_jq(jq) as invoke:
        for expr in lab.TEMPLATES:
            for reverse in (False, True):
                obj = lab.synthetic("no_members", reverse)
                process = invoke(expr, json.dumps(obj).encode("ascii"))
                require(process.returncode and b'Cannot index string with string "ip"' in process.stderr)
                require(len(process.stdout.splitlines()) == int(reverse))
                counts["partial_stdout"] += bool(process.stdout)
    with runner.table._sandbox(jq, query_tools=True) as folder:
        for expr in lab.TEMPLATES:
            for state in lab.STATES:
                for reverse in (False, True):
                    result = trial(api, folder, template, expr, lab.synthetic(state, reverse))
                    for arm, (complete, _) in result.items():
                        expected = (arm != "address" and state == "full") or (
                            arm == "slice" and state == "no_members"
                        )
                        require(complete == expected)
                        counts[arm] += complete
                    counts.update(cases=1, requests=4)
            for n in (1, 8, 32, 100):
                for ports in (1, 3):
                    result = trial(api, folder, template, expr, layouts.rich(n, ports), check_address=False)
                    old, a = result["member"]
                    new, b = result["slice"]
                    require(old and new)
                    bins.setdefault(n, Counter()).update(
                        pairs=1, member=a, slice=b, smaller=b < a, equal=b == a, larger=b > a
                    )
                    counts.update(rich=1, requests=3)
    return {
        "holmes": paged.upstream.SHA,
        "jq": lab.endpoint_controls._VERSION,
        "counts": counts,
        "content_bytes": bins,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    opts = cli.parse_args()
    print(json.dumps(run(opts.source, opts.jq), sort_keys=True))
