"""Check the two-column proposal with fixed Service objects on the isolated kubectl fixture."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experiments.tableprinter.service_pairs import COLUMNS, _isolated, _service
from triage import drift_repair
from triage.redecision import require

# Never pass a generated expression to kubectl. Check against an independent literal instead.
_VARIANTS = {
    "original": COLUMNS["original"],
    "drop": "NAME:.metadata.name,TYPE:.spec.type",
    "first": "NAME:.metadata.name,PORT:.spec.ports[0].port,TYPE:.spec.type,APP:.spec.selector.app",
    "all": COLUMNS["selector"],
}


def _proposal():
    params = {"namespace": "boutique", "kind": "services", "columns": _VARIANTS["original"]}
    fn = {"name": "kubernetes_tabular_query", "arguments": json.dumps(params)}
    req = {"id": "synthetic", "type": "function", "function": fn}
    h = [{"role": "assistant", "content": "", "tool_calls": [req]}]
    draft = drift_repair.preview_all_service_ports(h, compacted=False, issued=1)
    require(draft.state == "ready")
    revised = json.loads(draft.message["tool_calls"][0]["function"]["arguments"])
    require(revised == {**params, "columns": _VARIANTS["all"]})


def _run(server, invoke):
    _proposal()
    server.name = None
    seen = {}
    totals = Counter()
    for mode in ("app", "track", "absent"):
        obj = _service("frontend", "store", "different")
        if mode == "track":
            obj["spec"]["selector"] = {"track": "stable"}
        elif mode == "absent":
            del obj["spec"]["selector"]
        server.rows = [obj]
        for port in (443, 8443):
            obj["spec"]["ports"][1:] = [
                {"name": "https", "port": port, "targetPort": 8443, "protocol": "TCP"}
            ]
            for kind, columns in _VARIANTS.items():
                server.reads = []
                call = invoke("get", "services", "-n", "boutique", "-o", "custom-columns=" + columns)
                require(not server.errors and server.reads == [1])
                totals["reads"] += 1
                if kind == "original":
                    require(
                        call.returncode == 1
                        and call.stderr.strip() == "error: invalid array index .spec.ports["
                    )
                    totals["rejected"] += 1
                    continue
                require(call.returncode == 0 and not call.stderr)
                header, cells = [line.split() for line in call.stdout.splitlines()]
                require(header == [part.partition(":")[0] for part in columns.split(",")])
                expected = ["frontend", "ClusterIP"]
                if kind != "drop":
                    expected.insert(1, f"50051,{port}" if kind == "all" else "50051")
                    expected.append("store" if mode == "app" else "<none>")
                require(cells == expected)
                seen[mode, port, kind] = cells
                totals[kind + "_rows"] += 1
        for kind in ("drop", "first", "all"):
            changed = seen[mode, 443, kind] != seen[mode, 8443, kind]
            require(changed == (kind == "all"))
            totals[kind + "_changes"] += changed
    for port in (443, 8443):
        require(seen["track", port, "all"] == seen["absent", port, "all"])
        totals["ambiguous_selector_pairs"] += 1
    return totals


if __name__ == "__main__":
    print(json.dumps(_isolated(_run), sort_keys=True))
