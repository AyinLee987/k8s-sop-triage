"""Compare member and slice layouts with only fixed local jq and generated EndpointSlices."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import endpoint_joint_controls as lab
from triage import endpoint_retry, endpoint_slice_preview
from triage.redecision import require

# Keep the programs actually executed independent of private previews.
MEMBER = {
    lab.NUMBER: ".items[] | . as $slice | {name:.metadata.name,endpoints:[.endpoints[]? | "
    "{addresses:[.addresses[]?],conditions:.conditions,"
    "ports:if $slice.ports == null then null else [$slice.ports[]? | .port] end}]}",
    lab.RECORD: '.items[] | . as $slice | {svc:.metadata.labels["kubernetes.io/service-name"],ep:'
    "[.endpoints[]? | {addrs:[.addresses[]?],ready:.conditions.ready,port:$slice.ports}]}",
}
SLICE = {
    lab.NUMBER: ".items[] | {name:.metadata.name,endpoints:[.endpoints[]? | "
    "{addresses:[.addresses[]?],conditions:.conditions}],"
    "ports:if (.ports == null) then (null) else [.ports[] | .port] end}",
    lab.RECORD: '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],ep:'
    "[.endpoints[]? | {addrs:[.addresses[]?],ready:.conditions.ready}],"
    "sliceName:.metadata.name,port:.ports}",
}


def preview(expr):
    require(expr in lab.TEMPLATES)
    request = {"function": {"name": endpoint_retry._TOOL, "arguments": json.dumps(lab.params(expr))}}
    action = endpoint_retry._request(request, 1, 1)
    draft = endpoint_slice_preview._joint_candidate(action)
    require(draft and lab.targets(draft.params["jq_expr"]) == lab.targets(expr))
    return draft.params


def rich(members, ports):
    data = lab.synthetic("full", False)
    for i, row in enumerate(data["items"]):
        row["ports"] = [
            {"port": 8080 + 10 * i + p, "name": f"http-{p}", "protocol": "TCP"} for p in range(ports)
        ]
        row["endpoints"] = [
            {"addresses": [f"192.0.2.{1 + i * 100 + n}"], "conditions": {"ready": n % 2 == 0}}
            for n in range(members)
        ]
    return data


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


def verify(expr, obj, old, new):
    require(expr in lab.TEMPLATES)
    raw = expr == lab.RECORD
    key = "ep" if raw else "endpoints"
    port = "port" if raw else "ports"
    for s, before, after in zip(obj["items"], old, new, strict=True):
        name = s["metadata"]["name"]
        service = s["metadata"]["labels"]["kubernetes.io/service-name"]
        ids = {"svc": service} if raw else {"name": name}
        wanted = s.get("ports")
        if not raw and wanted is not None:
            wanted = [v["port"] for v in wanted]
        expected = [
            {"addrs": m["addresses"], "ready": m["conditions"]["ready"]} if raw else m for m in s["endpoints"]
        ]
        require(before == {**ids, key: [{**m, port: wanted} for m in expected]})
        added = {"sliceName": name} if raw else {}
        require(after == {**ids, **added, key: expected, port: wanted})


def compare(jq, expr, obj):
    first, second = lab.params(MEMBER[expr]), lab.params(SLICE[expr])
    require(lab.bound(expr).params == first and preview(expr) == second)
    old, new = [lab.invoke(jq, arg["jq_expr"], obj) for arg in (first, second)]
    verify(expr, obj, old, new)
    return size(old), size(new), size(first), size(second)


def run(path):
    bins = {}
    changes = Counter()
    with lab.endpoint_controls._verified_jq(path) as jq:
        for expr in lab.TEMPLATES:
            for state in lab.STATES:
                for reverse in (True, False):
                    compare(jq, expr, lab.synthetic(state, reverse))
                    changes.update(checked=1, preserved_empty_port_info=state == "no_members")
            for members in (1, 8, 32, 100):
                for ports in (1, 3):
                    old, new, before, after = compare(jq, expr, rich(members, ports))
                    bins.setdefault(members, Counter()).update(
                        old=old,
                        new=new,
                        old_request=before,
                        new_request=after,
                        smaller=new < old,
                        larger=new > old,
                        equal=new == old,
                    )
                    changes.update(
                        cases=1,
                        old=old,
                        new=new,
                        old_request=before,
                        new_request=after,
                        smaller=new < old,
                        larger=new > old,
                        equal=new == old,
                    )
    return {"per_slice": bins, "all": changes}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--jq", type=Path, required=True)
    print(json.dumps(run(cli.parse_args().jq), sort_keys=True))
