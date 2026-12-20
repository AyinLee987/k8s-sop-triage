"""Check the fixed cart completion filter through the pinned dispatcher with in-memory log reads."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import replace
from itertools import product
from pathlib import Path

from scripts import log_source_handoffs as source
from triage import cart_write_filter, holmes_io
from triage.redecision import require


def _event(ms, status=302, path="/cart"):
    return ms, json.dumps(
        {
            "http.req.path": path,
            "message": "request complete",
            "http.req.method": "POST",
            "http.resp.status": status,
            "http.resp.took_ms": 70,
            "http.req.id": f"private-{ms}",
        }
    )


def examples():
    fields = holmes_io.parse_object(json.dumps(cart_write_filter.fields()))
    case = source.lab.stages.Case(
        (_event(663), _event(701, path="/cart/checkout"), _event(1350, 500)),
        include=fields["filter"],
        exclude=fields["exclude_filter"],
        limit=20,
    )
    yield "empty_at_seconds", case, (500, 830)
    yield "crossing", case, (500, 1550)
    yield "whole", case, (0, 2000)
    yield "cap", replace(case, limit=1), (0, 2000)
    yield "no_match", replace(case, rows=case.rows[1:2]), (500, 830)
    # Same hits, but not the reviewed string.
    yield "changed", replace(case, include=case.include + "(?:)"), (500, 1550)
    yield "exclude", replace(case, exclude="noise"), (500, 1550)


def run(root):
    result = Counter()
    for precise, state in product((False, True), ("empty", "failed")):
        for label, sample, span in examples():
            packets = {}
            for mode in ("off", "all", "sources"):
                h, clients, _, note = source.issued(
                    root,
                    mode,
                    [{"role": "user", "content": "Check the cart."}],
                    [],
                    sample,
                    span,
                    state,
                    precise=precise,
                )
                require("http.req" not in note and "private" not in note)
                packets[mode] = json.dumps([h, clients], ensure_ascii=False, allow_nan=False)
                result["calls"] += 1
                require(packets[mode] == packets["off"])
                supported = label in ("empty_at_seconds", "crossing", "whole")
                timing = supported and (mode == "all" or (mode == "sources" and label != "whole"))
                if mode == "off":
                    require(not note)
                elif mode == "sources":
                    require("当前" in note and ("前一容器读取失败" in note) == (state == "failed"))
                    result["source_notes"] += 1
                else:
                    require(bool(note) == timing)
                require(("筛选起" in note) == timing)
                if timing:
                    result["time_notes"] += 1
                    require(("与请求一致" in note) == (label == "whole" or precise))
                    if label == "empty_at_seconds" and not precise:
                        require("显示上限前有 1 行" in note)
                        result["empty_notes"] += 1
                text = clients[-1]["result"]["data"]
                if label in ("empty_at_seconds", "crossing", "whole"):
                    require(("private-663" in text) == (precise or label != "empty_at_seconds"))
                    require(
                        ("private-1350" in text) == (label == "whole" or (precise and label == "crossing"))
                    )
                    require("private-701" not in text)
            result["compared"] += 1
    return dict(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
