"""Print five fixed ReplicaSet tables via an isolated loopback client on the same jq control objects."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experiments.tableprinter import service_pairs
from scripts import revision_projection_controls as controls
from triage.redecision import require

_VERSION = {"groupVersion": "apps/v1", "version": "v1"}
_GROUP = {"name": "apps", "versions": [_VERSION], "preferredVersion": _VERSION}
_DISCOVERY = {
    **service_pairs.DISCOVERY,
    "/apis": {"kind": "APIGroupList", "apiVersion": "v1", "groups": [_GROUP]},
    "/apis/apps/v1": {
        "kind": "APIResourceList",
        "apiVersion": "v1",
        "groupVersion": "apps/v1",
        "resources": [
            {
                "name": "replicasets",
                "namespaced": True,
                "kind": "ReplicaSet",
                "singularName": "replicaset",
                "verbs": ["list", "get"],
            }
        ],
    },
}


class _ReplicaSets(service_pairs.API):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in _DISCOVERY:
            data = _DISCOVERY[url.path]
        elif url.path == "/apis/apps/v1/namespaces/boutique/replicasets" and not (
            parse_qs(url.query, keep_blank_values=True).keys() - {"timeout", "limit"}
        ):
            self.server.reads += 1
            data = {
                "apiVersion": "apps/v1",
                "kind": "ReplicaSetList",
                "items": [r for r, _ in controls._fixtures()],
            }
        else:
            self.server.errors.append("unexpected path")
            self.send_error(404)
            return
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _run(server, invoke):
    totals = Counter()
    expected = {v["n"]: v for _, v in controls._fixtures()}
    for order in controls._ORDERS:
        columns = ",".join(k.upper() + ":" + controls._TABLE[k] for k in order)
        server.reads = 0
        result = invoke("get", "replicasets", "-n", "boutique", "-o", "custom-columns=" + columns)
        require(not result.returncode and not result.stderr and not server.errors and server.reads == 1)
        header, *rows = [line.split() for line in result.stdout.splitlines()]
        require(header == list(order.upper()) and len(rows) == len(expected))
        require({row[0] for row in rows} == expected.keys())
        for row in rows:
            source = expected[row[0]]
            require(row[order.index("v")] == "<none>")
            for key, value in zip(order, row, strict=True):
                if key == "v":
                    continue
                target = source[key]
                if key == "a":
                    target = ",".join(target)
                require(value == ("<none>" if target is None else str(target)))
                totals["other_cells"] += 1
            totals["rows"] += 1
            totals["nonempty_revision_hidden"] += source["v"] not in (None, "")
        totals["tables"] += 1
    return totals


if __name__ == "__main__":
    print(json.dumps(service_pairs._isolated(_run, handler=_ReplicaSets), sort_keys=True))
