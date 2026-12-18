"""Separate a narrow product-page premise from the action to exclude a service.

Read only public terminal text and corroborated aggregate evidence. The four cells
edit existing output in memory, never a model's decisions or a stored message.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import (
    cart_claim,
    cart_decision_review,
    catalog_answer,
    catalog_coach,
    catalog_scope,
    decision_format,
    holmes_io,
    tool_coach,
    trajectory,
)
from triage.redecision import require

_REC = catalog_scope._REC


def _read(pending):
    """Parse the two output channels separately, without querying the advice gate."""
    report = cart_claim._report(pending)
    require(report is not None)
    premise = catalog_answer._premise({}, pending["content"])
    if premise:
        require(premise["kind"] == "product_route")

    def entries(key):
        return [
            i for i, item in enumerate(report.get(key, ())) if trajectory.services(item["object"]) == [_REC]
        ]

    return {
        "line": premise["line"] if premise else None,
        "excluded": entries("not_causes"),
        "named_cause": entries("root_causes"),
    }


def _references(why, line):
    """Presence only. A lexical overlap is not a proof of dependency."""
    ticks = chr(96) * 3
    example = why.strip() + "\n" + ticks + "json\n{}\n" + ticks
    return {
        "line_pointer": bool(
            re.search(rf"第\s*{line}\s*行|(?<![0-9a-z])L{line}(?![0-9])", why, re.IGNORECASE)
        ),
        "product_ids": bool(re.search(r"\bproduct_ids\b", why, re.ASCII | re.IGNORECASE)),
        "single": bool(re.search(r"单(?:个)?\s*(?:id|编号|商品)|单条", why, re.IGNORECASE)),
        "product_page": bool(re.search(r"商品(?:详情)?页|/product/", why, re.IGNORECASE)),
        "same_pattern": bool(catalog_answer._premise({}, example)),
    }


def _cell(pending, line, index, *, premise, excluded):
    text = pending["content"]
    report = cart_claim._report(pending)
    if not excluded:
        fence = holmes_io.json_fence(text)
        require(fence and fence.blocks == 1 and fence.multiline)
        report["not_causes"].pop(index)
        text = (
            text[: fence.body_start] + json.dumps(report, ensure_ascii=False) + "\n" + text[fence.body_end :]
        )
    if not premise:
        lines = text.splitlines(keepends=True)
        old = lines[line - 1]
        lines[line - 1] = "现有编号数不足以推断商品页查推荐的频率。" + old[len(old.rstrip()) :]
        text = "".join(lines)
    variant = {"role": "assistant", "content": text}
    require(holmes_io._same_json(cart_claim._report(variant), report))
    return variant


def controls(history, pending):
    initial = _read(pending)
    line = initial["line"]
    require(line and len(initial["excluded"]) == 1 and not initial["named_cause"])
    index = initial["excluded"][0]
    why = cart_claim._report(pending)["not_causes"][index]["why"]
    require(type(why) is str and 0 < len(why) <= 4096)
    cells = []
    for claim in (True, False):
        for exclude in (True, False):
            variant = _cell(pending, line, index, premise=claim, excluded=exclude)
            observed = _read(variant)
            require(
                observed
                == {
                    "line": line if claim else None,
                    "excluded": [index] if exclude else [],
                    "named_cause": [],
                }
            )
            note = catalog_answer.review(history, variant)
            cells.append({**observed, "advice": note["kind"] if note else None})
    return {"references": _references(why, line), "cells": cells}


def evidence(history, archive):
    # The route counterexample and the source fields depend exclusively on
    # earlier visible pages, not on what the final assistant eventually says.
    if not (bundle := catalog_coach._evidence(history)):
        return None
    turn, _, table, pages = bundle
    if not (route := catalog_coach._route(table, pages)):
        return None
    slots = {r["tool_call_id"]: i for i, r in enumerate(archive, 1)}
    arrivals = {p["issued"]: (p, r, m) for p, r, m in tool_coach._arrivals(history, latest_only=False)}
    require(len(slots) == len(archive) == len(arrivals))
    refs = {}
    for key, ref in (("image", table), ("frontend", route["frontend"]), ("lists", route["lists"])):
        pos, req, reply = arrivals[ref["issued"]]
        require(all(pos[k] == ref[k] for k in pos) and pos["visible_from"] <= turn)
        slot = slots[req["id"]]
        require(cart_decision_review._confirmed(archive[slot - 1], req, reply))
        refs[key] = {**ref, "archive": slot}
    (lists,) = [rows for ref, rows in pages[_REC] if ref == route["lists"]]
    sizes = Counter(len(ids) for _, ids in lists)
    require(sum(sizes.values()) == route["lists"]["shown"])
    return {
        "turn": turn,
        "source_visible": route["visible_from"],
        "sources": refs,
        "products": route["products"],
        "interior": route["interior"],
        "lengths": dict(sorted(sizes.items())),
    }


def collect():
    counts = Counter()
    cases = {}
    for label, messages, archive in redecision.histories():
        counts["runs"] += 1
        pending = {k: messages[-1][k] for k in ("role", "content")}
        require(not messages[-1].get("tool_calls"))
        if (
            not (status := decision_format.inspect(pending))
            or status["final"] != "complete"
            or not cart_claim._report(pending)
        ):
            continue
        counts["readable"] += 1
        seen = _read(pending)
        counts["premise"] += int(seen["line"] is not None)
        counts["exclusions"] += int(bool(seen["excluded"]))
        if seen["line"] is None:
            continue
        history = messages[:-1]
        row = {"initial": seen, "evidence": evidence(history, archive)}
        if len(seen["excluded"]) == 1 and not seen["named_cause"]:
            counts["joint"] += 1
            row.update(controls(history, pending))
        cases[label] = row
    return {"counts": dict(counts), "cases": cases}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - hide all raw strings on malformed inputs
        raise SystemExit("Could not independently verify the decision fields.") from None
