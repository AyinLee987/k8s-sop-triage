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
    decision_terminal,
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


def _other_mentions(report):
    """Indices only. Do not turn a secondary name or a parenthesis into a decision."""
    mixed, notes = [], []
    for i, item in enumerate(report["not_causes"]):
        name = item["object"]
        found = trajectory.services(name)
        if _REC in found and len(found) > 1:
            primary = trajectory.object_services(name)
            if _REC in primary and len(primary) > 1:
                mixed.append(i)
            else:
                notes.append(i)
    return {"mixed": mixed, "other_mentions": notes}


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


def _cell(pending, line, index, *, premise, excluded, remove=()):
    text = pending["content"]
    report = cart_claim._report(pending)
    drop = set(remove)
    if not excluded:
        drop.add(index)
    if drop:
        fence = holmes_io.json_fence(text)
        require(fence and fence.blocks == 1 and fence.multiline)
        for i in sorted(drop, reverse=True):
            report["not_causes"].pop(i)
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
    report = cart_claim._report(pending)
    mentions = _other_mentions(report)
    groups = mentions["mixed"] + mentions["other_mentions"]
    turn = 1 + sum(m["role"] == "assistant" for m in history)
    cells = []
    for remove in [(), tuple(groups)] if groups else [()]:
        position = index - sum(i < index for i in remove)
        for claim in (True, False):
            for exclude in (True, False):
                variant = _cell(pending, line, index, premise=claim, excluded=exclude, remove=remove)
                observed = _read(variant)
                require(
                    observed
                    == {
                        "line": line if claim else None,
                        "excluded": [position] if exclude else [],
                        "named_cause": [],
                    }
                )
                note = catalog_answer.review(history, variant)
                terminal = decision_terminal.review(history, variant, turn)
                located = None
                if terminal and terminal["kind"] == "check_recommendation_product_route":
                    located = terminal["check"]["line"]
                other = _other_mentions(cart_claim._report(variant))
                require(sum(map(len, other.values())) == len(groups) - len(remove))
                cells.append(
                    {**observed, **other, "advice": note["kind"] if note else None, "located_line": located}
                )
    return {"references": _references(why, line), **mentions, "cells": cells}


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
        mentions = _other_mentions(cart_claim._report(pending))
        for key, values in mentions.items():
            counts[key] += int(bool(values))
            counts["with_exclusion_and_" + key] += int(bool(values and seen["excluded"]))
        counts["listed_single_or_mixed"] += int(bool(seen["excluded"] or mentions["mixed"]))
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
