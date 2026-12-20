"""Observe the pinned recommendation method with controlled, valid choices and in-memory stubs."""

from __future__ import annotations

import argparse
import ast
import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from .upstream import REVISION

SOURCE = Path("src/recommendationservice/recommendation_server.py")
DIGEST = "4d777f010e019de588138239272e272f2ea54b8536aa0b34fb5faf76739d343c"
PREFIX = "[Recv ListRecommendations] product_ids="


def _load(root):
    path = root / (SOURCE.relative_to("src") if root.name == "src" else SOURCE)
    data = path.read_bytes()
    if sha256(data).hexdigest() != DIGEST:
        raise ValueError("recommendation source mismatch, use original v0.10.3 LF bytes")
    # Only the verified method runs. Do not import the service or initialize
    # network transports, environment-sensitive modules, or cloud clients.
    (service,) = [
        n for n in ast.parse(data).body if isinstance(n, ast.ClassDef) and n.name == "RecommendationService"
    ]
    (method,) = [
        n for n in service.body if isinstance(n, ast.FunctionDef) and n.name == "ListRecommendations"
    ]
    return compile(ast.Module(body=[method], type_ignores=[]), str(SOURCE), "exec")


def _trial(code, catalog, seeds, *, tick=None):
    events = []
    lines = []
    available = list(set(catalog) - set(seeds))

    def lookup(_):
        events.append("list")
        if tick:
            tick("client_start")
        result = SimpleNamespace(products=[SimpleNamespace(id=x) for x in catalog])
        if tick:
            tick("client_end")
        return result

    def sample(population, count):
        # The pinned method samples indices from a list made from a set. Choose
        # a legal order deterministically even if PYTHONHASHSEED differs.
        events.append("sample")
        if tick:
            tick("selection")
        if list(population) != list(range(len(available))) or count != min(5, len(available)):
            raise ValueError("unexpected sampling domain")
        return sorted(population, key=available.__getitem__)[:count]

    def log(line):
        events.append("log")
        if tick:
            tick("marker")
        lines.append(line)

    def response():
        events.append("response")
        if tick:
            tick("response")
        return SimpleNamespace(product_ids=[])

    namespace = {
        "product_catalog_stub": SimpleNamespace(ListProducts=lookup),
        "demo_pb2": SimpleNamespace(Empty=object, ListRecommendationsResponse=response),
        "random": SimpleNamespace(sample=sample),
        "logger": SimpleNamespace(info=log),
    }
    exec(code, namespace)  # noqa: S102 - one method from the SHA-256 pinned file only
    request = SimpleNamespace(product_ids=list(seeds))
    if tick:
        tick("start")
    result = namespace["ListRecommendations"](None, request, None)
    if tick:
        tick("end")
    returned = result.product_ids
    if (
        events != ["list", "sample", "log", "response"]
        or lines != [PREFIX + repr(returned)]
        or sorted(set(catalog) - set(seeds))[:5] != returned
    ):
        raise ValueError("unexpected catalog, recommendation or log semantics")
    return lines[0], len(returned)


def run(source: Path):
    code = _load(source.resolve())
    catalog = [f"DEMO{i:06d}" for i in range(9)]
    cases, groups = [], {}
    for n in range(10):
        line, count = _trial(code, catalog, catalog[len(catalog) - n :])
        group = groups.setdefault(line, len(groups) + 1)
        cases.append({"requested": n, "logged": count, "returned": count, "identical_log_group": group})
    if [c["identical_log_group"] for c in cases] != [1, 1, 1, 1, 1, 2, 3, 4, 5, 6]:
        raise ValueError("counterexample could not be reproduced")
    return {"revision": REVISION, "source_sha256": DIGEST, "catalog": len(catalog), "cases": cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="local source root or its src directory")
    args = parser.parse_args()
    print(json.dumps(run(args.source), separators=(",", ":")))


if __name__ == "__main__":
    main()
