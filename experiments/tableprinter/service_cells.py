"""Collect fixed kubectl cell values for local multi-port Service contrasts.

Run this script with Python to regenerate service-cells.json. Never consumes
authored expressions, historical data, or a real Kubernetes client context.
"""

from __future__ import annotations

import json
import re
from itertools import product
from pathlib import Path

if __package__:
    from .service_pairs import _isolated, _service
else:
    from service_pairs import _isolated, _service

SERVICES = ("shippingservice", "paymentservice", "cartservice", "productcatalogservice")
NAMES = ("grpc", "metrics")
PORTS = (50051, 9090)
PATHS = [
    ".metadata.name",
    ".metadata.labels",
    ".metadata.labels.app",
    ".spec.type",
    ".spec.selector",
    ".spec.selector.app",
    ".spec.selector.track",
    ".spec.ports",
    *(
        ".spec.ports" + index + suffix
        for index in ("[*]", "[0]", "[1]", "[]")
        for suffix in ("", ".name", ".port", ".targetPort", ".protocol")
    ),
]


def _read(server, invoke):
    # Every list contains the same four distinct names. Request all fields
    # together so no coordinate is inferred by joining separate responses.
    server.name = None
    server.reads = []
    columns = ",".join(f"C{i}:{path}" for i, path in enumerate(PATHS))
    call = invoke("get", "services", "-n", "boutique", "--no-headers", "-o", "custom-columns=" + columns)
    if server.errors or server.reads != [len(SERVICES)] or call.returncode or call.stderr:
        raise RuntimeError(f"failed to print fixed Services: {server.errors}, {server.reads}, {call.stderr}")
    for expected, line in zip(SERVICES, call.stdout.splitlines(), strict=True):
        # The printer pads columns with multiple spaces. Our fixed map
        # entries contain only single spaces, which must stay in the cell.
        cells = re.split(r" {2,}", line.strip())
        if len(cells) != len(PATHS) or cells[0] != expected or not all(cells):
            raise RuntimeError("unexpected Service table layout")
        # Pin this observed behavior for these two-element arrays only.
        values = dict(zip(PATHS, cells, strict=True))
        for path, value in values.items():
            if "[]" in path and value != values[path.replace("[]", "[0]")]:
                raise RuntimeError("empty subscript no longer prints the first entry")
        if values[".spec.ports[].name"] == values[".spec.ports[*].name"]:
            raise RuntimeError("wildcard no longer distinguishes the second named port")
        yield cells


def _run(server, invoke):
    result = {name: [] for name in SERVICES}
    for names, ports, other, extra in product(
        (NAMES, NAMES[::-1]), (PORTS, PORTS[::-1]), (False, True), (False, True)
    ):
        server.rows = []
        for name in SERVICES:
            obj = _service(name, "other" if other else name, name)
            if extra:
                obj["spec"]["selector"]["track"] = "canary"
            # Hold targetPort fixed by position when either port or name changes.
            obj["spec"]["ports"] = [
                {"name": key, "port": port, "targetPort": target, "protocol": "TCP"}
                for key, port, target in zip(names, ports, PORTS, strict=True)
            ]
            server.rows.append(obj)
        for obj, cells in zip(server.rows, _read(server, invoke), strict=True):
            name = obj["metadata"]["name"]
            result[name].append(
                {
                    "service": name,
                    "names": list(names),
                    "ports": list(ports),
                    "selector": obj["spec"]["selector"],
                    "cells": cells,
                }
            )
    return {"client": "v1.36.1", "paths": PATHS, "rows": [r for group in result.values() for r in group]}


def generate():
    return _isolated(_run)


if __name__ == "__main__":
    path = Path(__file__).with_name("service-cells.json")
    path.write_text(json.dumps(generate(), indent=2) + "\n", encoding="utf8", newline="\n")
