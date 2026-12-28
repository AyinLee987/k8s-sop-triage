"""Rank only visible evidence, within a single archived report. No task labels in the ranking."""

from __future__ import annotations

import argparse
import math
import random
import re
from collections import Counter
from pathlib import Path

from scripts.harness_session import digest, safe
from scripts.p0_step_trial import seal
from scripts.redecision import _records
from triage import holmes_io, tool_evidence, trajectory

CASES = tuple(f"FL{q:02}-r{n}" for q in (5, 6, 9) for n in range(1, 3 if q == 6 else 4))
WORDS = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]+")
LOG = "fetch_pod_logs"


def tokens(text):
    for token in WORDS.findall(text.lower()):
        if token[0] > "\u4dff" and len(token) > 1:
            for start in range(len(token) - 1):
                yield token[start : start + 2]
        else:
            yield token


def bm25(query, docs):
    collection = [Counter(t for s in parts for t in tokens(s)) for parts in docs]
    n = len(collection)
    if not n:
        return []
    mean = sum(d.total() for d in collection) / n or 1
    q = sorted(set(tokens(query)))
    inv = {
        t: math.log(
            1 + (n - (df := sum(t in d for d in collection)) + 0.5) / (df + 0.5)
        )
        for t in q
    }
    result = []
    for doc in collection:
        penalty = 1.2 * (0.25 + 0.75 * doc.total() / mean)
        result.append(
            sum(inv[t] * doc[t] * 2.2 / (doc[t] + penalty) for t in q if doc[t])
        )
    return result


def select(query, pages):
    """Input ordering is first visibility, breaking ties by actual message position."""
    scores = bm25(query, [p["parts"] for p in pages])
    order = list(range(len(pages)))
    if len(order) < 2:
        raise ValueError("two pages unavailable")
    top = sorted(order, key=lambda i: -scores[i])
    base = []
    for front in (True, False):
        for i, p in enumerate(pages):
            if (
                p["kind"] == "log"
                and bool(p["object"].startswith("frontend-")) == front
            ):
                base.append(i)
                break
    base.extend(i for i in order if i not in base)
    first = top[0]
    alt = next(
        (
            i
            for i in top[1:]
            if scores[i] > 0 and pages[i]["kind"] != pages[first]["kind"]
        ),
        top[1],
    )
    return dict(zip("ABCD", [order[:2], base[:2], top[:2], [first, alt]], strict=True))


def clip(body):
    return [body] if len(body) <= 12000 else [body[:6000], body[-6000:]]


def extract(history, archive):
    saved = {item["tool_call_id"]: item for item in archive}
    if len(saved) != len(archive):
        raise ValueError("duplicate archive key")
    calls = {}
    seen = set()
    turn = 0
    missing = 0
    pages = []
    for msg in history:
        if msg["role"] == "assistant":
            turn += 1
            for request in msg.get("tool_calls") or []:
                cid = request["id"]
                if cid in calls:
                    raise ValueError("duplicate query")
                calls[cid] = (len(calls) + 1, request["function"])
        if msg["role"] != "tool":
            continue
        cid = msg["tool_call_id"]
        issued, fn = calls[cid]
        entry = saved.pop(cid)
        name = fn["name"]
        if entry["tool_name"] != name:
            raise ValueError("conflicting tool name")
        if (name != LOG and not name.startswith("kubernetes_")) or entry["result"][
            "status"
        ] != "success":
            continue
        try:
            args = holmes_io.parse_object(fn["arguments"])
        except (ValueError, TypeError):
            missing += 1
            continue
        problem, body = tool_evidence.unpack(
            msg["content"], args, cid, name, require_echo=True
        )
        if (
            problem
            or not body.strip()
            or tool_evidence.problem(
                entry, args, msg, body.strip(), compare_archive=True
            )
        ):
            missing += 1
            continue
        parts = clip(body)
        if tuple(parts) in seen:
            continue
        seen.add(tuple(parts))
        label = args["pod_name"] if name == LOG else args.get("kind", "")
        pages.append(
            {
                "issued": issued,
                "available": turn + 1,
                "kind": "log" if name == LOG else "resource",
                "object": label,
                "parts": parts,
            }
        )
    if saved:
        raise ValueError("missing tool")
    return pages, missing


def corpus():
    out = {}
    for case, raw in _records():
        if case not in CASES:
            continue
        report = trajectory.parse_report(raw)
        lead = next(c for c in report["root_causes"] if c["role"] == "primary")
        query = "\n".join([lead["object"], lead["cause"], *lead["evidence"]])
        pages, missing = extract(holmes_io.evidence_history(raw), raw["tool_calls"])
        out[case] = (query, pages, missing)
    if tuple(out) != CASES:
        raise ValueError("study cohort changed")
    return out


def shuffled(cases):
    order = [(c, i) for c, (_, pages, _) in cases.items() for i in range(len(pages))]
    random.Random(2026122844).shuffle(order)
    return {key: id for id, key in enumerate(order, 1)}


def pack(root, cases, audit):
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    for (case, i), slot in shuffled(cases).items():
        p = cases[case][1][i]
        for part in p["parts"]:
            safe(part)
        seal(
            root / f"page-{slot:03}.json",
            {"kind": p["kind"], "object": p["object"], "parts": p["parts"]},
            audit,
        )
    seal(
        root / "manifest.json",
        {"cohort": digest(cases), "order": digest(list(shuffled(cases)))},
        audit,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--prepare", action="store_true")
    args = cli.parse_args()
    if args.root.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        cli.error("use a private folder")
    cases = corpus()
    pack(args.root, cases, not args.prepare)
    print(len(shuffled(cases)), "private pages")


if __name__ == "__main__":
    main()
