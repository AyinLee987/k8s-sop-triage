"""Exercise per-request attribution over two real, local OTLP/gRPC exports."""

from __future__ import annotations

import argparse
import json
import random
from copy import deepcopy
from pathlib import Path

from triage.product_spans import review

from . import upstream
from .recommendation_wait import _run_overlay


def _check(ok):
    if not ok:
        raise ValueError("unexpected product wire control")


def _relabeled(batches, tickets):
    # The lab assigns indices as parents and RPCs are observed. Break this
    # correlation and permute batches, rows, responses and ticket order.
    batches, tickets = deepcopy((batches, tickets))
    labels = [r["parent"] for r in tickets]
    labels.extend(r["id"] for group in batches for r in group)
    labels.extend(r["id"] for t in tickets for r in t["received"])
    unique = sorted(set(labels))
    rng = random.Random(1211)
    rename = dict(zip(unique, rng.sample(range(1000, 100000), len(unique)), strict=True))
    for group in batches:
        for row in group:
            row["id"] = rename[row["id"]]
            row["parent"] = rename[row["parent"]]
        rng.shuffle(group)
    for t in tickets:
        t["parent"] = rename[t["parent"]]
        for r in t["received"]:
            r["id"] = rename[r["id"]]
    keys = [t["parent"] for t in tickets]
    rng.shuffle(tickets)
    rng.shuffle(batches)
    return batches, keys, tickets


def _controls(batches, tickets, plain, checked):
    shuffled, keys, receipts = _relabeled(batches, tickets)
    replay = shuffled[::-1] + shuffled
    _check(review(replay, keys) == plain and review(replay, keys, receipts=receipts) == checked)
    for group in shuffled:
        for row in group:
            row["start_ns"] = row["end_ns"] = 0
    for expected, extra in ((plain, None), (checked, receipts)):
        collapsed = review(shuffled, keys, receipts=extra)
        for before, after in zip(expected, collapsed, strict=True):
            if "timing" in before:
                before = dict(before, timing="unresolved", zero_width=before["observed"])
            _check(before == after)


def _exchange(batches, keys):
    # Exchange just the external edges of two same-sized HTTP 200 failures.
    changed = deepcopy(batches)
    swap = {keys[1]: keys[2], keys[2]: keys[1]}
    for batch in changed:
        for row in batch:
            if row["method"] == "GET /product":
                row["parent"] = swap.get(row["parent"], row["parent"])
    return changed


def _swap(batches, tickets, keys, plain):
    changed = _exchange(batches, keys)
    by_edge = review(changed, keys)
    _check(by_edge == [plain[0], plain[2], plain[1]])
    audited = review(changed, keys, receipts=tickets)
    _check([r["receipt"] for r in audited] == ["matched", "conflict", "conflict"])
    return {
        "wrong_by_edge": sum(
            x["seen_errors"] != y["seen_errors"] for x, y in zip(by_edge, plain, strict=True)
        ),
        "caught_with_receipts": sum(x["receipt"] == "conflict" for x in audited),
    }


def compare(data, *, partial: bool):
    """Check the injection separately from either reader's classification."""
    batches, tickets = data["batches"], data["tickets"]
    _check(data["flushed"] is True and data["stopped"] is True)
    _check(all(type(data[k]) is int for k in ("offered", "rejected", "sdk_errors")))
    _check(data["offered"] == 31 and data["rejected"] == data["sdk_errors"] == int(partial))
    _check(len(batches) == 8 and all(1 <= len(b) <= 4 for b in batches))
    rows = [r for b in batches for r in b]
    _check(len({r["id"] for r in rows}) == len(rows) == 31 - int(partial))
    _check(
        [(t["http"], t["cards"], len(t["received"])) for t in tickets]
        == [(200, 4, 11), (200, 0, 6), (200, 0, 11)]
    )
    _check(tickets[1]["bytes"] == tickets[2]["bytes"])
    keys = [t["parent"] for t in tickets]
    plain = review(batches, keys)
    checked = review(batches, keys, receipts=tickets)
    parents = [r for r in rows if r["method"] == "GET /product"]
    _check(max(r["start_ns"] for r in parents) <= min(r["end_ns"] for r in parents))
    _check([r["observed"] for r in plain] == [11, 6, 11 - int(partial)])
    _check([r["receipt"] for r in checked] == ["matched", "matched", "missing" if partial else "matched"])
    _check(all(r["receipt"] == "unverified" and r["confirmed_detail_attempt"] is None for r in plain))
    _check(
        [r["seen_errors"] for r in plain]
        == [
            [],
            [{"method": "ListRecommendations", "code": 14}],
            [] if partial else [{"method": "GetProduct", "code": 14}],
        ]
    )
    _check([r.get("confirmed_detail_attempt") for r in checked] == [None, None, None if partial else 5])
    missing = [r for t in tickets for r in t["received"] if r["id"] not in {s["id"] for s in rows}]
    _check(missing == ([tickets[2]["received"][-2]] if partial else []))
    if partial:
        _check(missing[0]["detail"] == 5 and missing[0]["code"] == 14)
    _controls(batches, tickets, plain, checked)
    batch = {r["id"]: i for i, b in enumerate(batches) for r in b}
    early = {
        r["parent"] for r in rows if r["method"] != "GET /product" and batch[r["id"]] < batch[r["parent"]]
    }
    result = {k: data[k] for k in ("offered", "rejected", "sdk_errors", "flushed", "stopped")}
    result.update(
        accepted=len(rows),
        batches=len(batches),
        children_in_earlier_batch=len(early),
        zero_width_rpc=sum(r["zero_width"] for r in plain),
        trace_only=plain,
        with_receipts=checked,
    )
    if not partial:
        result["exchanged_parents"] = _swap(batches, tickets, keys, plain)
    return result


def run(source: Path):
    out = {"revision": upstream.REVISION}
    for loss, label in ((False, "normal"), (True, "partial")):
        data = _run_overlay(
            source,
            "TestProductWireLoss" if loss else "TestProductWire",
            ("product_route_test.go", "product_wire_test.go"),
            "PRODUCT_WIRE ",
            collector=True,
        )
        out[label] = compare(data, partial=loss)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", required=True, type=Path, help="pinned Boutique checkout or its src directory"
    )
    print(json.dumps(run(parser.parse_args().source), separators=(",", ":")))


if __name__ == "__main__":
    main()
