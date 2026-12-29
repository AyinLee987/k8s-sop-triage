"""Locate exact claims in the paired retrieval trial. No model calls or repairs."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

from scripts import harness_session as h
from scripts import health_exclusions as hx
from scripts import health_locator_trial as trial

OUTPUT = hx.PAPER.with_name("HEALTH_LOCATIONS.csv")


def annotations():
    with hx.PAPER.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    hx.summary(rows)
    by_key = {(int(r["id"]), r["reader"]): r for r in rows}
    return {i: [by_key[i, k] for k in "ab"] for i in range(1, 25)}


def kind(pair):
    return ("negative", "split", "positive")[sum(r["level"] == "3" for r in pair)]


def intersects(start, size, ref):
    pos, width = int(ref["start"]), int(ref["size"])
    overlap = min(start + size, pos + width) - max(start, pos)
    return overlap >= 16 and 2 * overlap >= min(width, size)


def mentions(i, target):
    """Objects from the two original annotations. Never provided to the reviewer."""
    text = target.lower()
    if i == 12:
        return any(x in text for x in ("productcatalog", "商品目录", "目录服务"))
    if i == 17 and ("cartservice" in text or "购物车" in text):
        return True
    return "frontend" in text or "前端" in text


def validate_answer(paper, res):
    if set(res) != set(trial.SHAPE["properties"]):
        raise ValueError("changed response format")
    for k, d in trial.SHAPE["properties"].items():
        if type(res[k]) is not {"string": str, "integer": int, "boolean": bool}[
            d["type"]
        ] or ("enum" in d and res[k] not in d["enum"]):
            raise ValueError("invalid field")
    if not res["found"]:
        return (
            -1,
            res["action"] == "none"
            and not any(v for k, v in res.items() if k != "action"),
        )
    raw = paper.get(str(res["turn"]), "")
    quote = res["quote"]
    start = raw.find(quote) if quote else -1
    unique = start >= 0 and raw.find(quote, start + 1) < 0
    ctx = res["context_quote"]
    turn = res["context_turn"]
    context_ok = (
        bool(
            ctx
            and ctx.strip()
            and 0 < turn <= res["turn"]
            and ctx in paper.get(str(turn), "")
        )
        if ctx
        else turn == 0
    )
    valid = bool(
        unique
        and quote.strip()
        and len(quote) <= 240
        and res["target"].strip()
        and res["next_step"].strip()
        and context_ok
        and res["action"] != "none"
    )
    return (start if unique else -1), valid


def read(folder, paper, arm, *, trial=trial):
    key = h.digest([h.EXECUTOR, trial.prompt(paper, arm), trial.SHAPE, None])
    sess = h.get(folder / "session.json")
    decoded = h.decode((folder / "events.jsonl").read_bytes(), folder, False)
    if (
        sess["input_hash"] != key
        or sess["model"] != h.EXECUTOR
        or sess["effort"] != "high"
        or h.get(folder / "schema.json") != trial.SHAPE
        or h.get(folder / "input.json")
        != {"model": h.EXECUTOR, "prompt": trial.prompt(paper, arm), "input_hash": key}
        or any(decoded[k] != sess[k] for k in ("result", "usage", "reads"))
        or sess["reads"]
    ):
        raise ValueError("receipt mismatch")
    return sess


def extract(parent, study):
    papers = trial.frozen(parent)
    labels = annotations()
    for i, first, second in trial.batch():
        paper = papers[i]
        for seq, arm in enumerate((first, second), 1):
            sess = read(study / f"{i:02}-{arm}", paper, arm)
            res = sess["result"]
            start, valid = validate_answer(paper, res)
            usage = sess["usage"]
            yield {
                "id": i,
                "arm": arm,
                "order": seq,
                "group": kind(labels[i]),
                "found": int(res["found"]),
                "valid": int(valid),
                "turn": res["turn"],
                "start": start,
                "size": len(res["quote"]),
                "same_target": int(
                    kind(labels[i]) == "positive"
                    and res["found"]
                    and mentions(i, res["target"])
                ),
                "withdrawn": int(res["withdrawn"]),
                "action": res["action"],
                "tokens": usage["input_tokens"] + usage["output_tokens"],
                "cached": usage["cached_input_tokens"],
                "seconds": sess["seconds"],
                "anchor": h.digest(res["quote"]) if res["quote"] else "",
                "receipt": h.digest(sess),
            }


def position(row, pair):
    if not row["valid"]:
        return "invalid"
    if not row["found"]:
        return "silent"
    if kind(pair) != "positive":
        return "alert"
    a, b = pair
    if a["turn"] != b["turn"]:
        raise ValueError("different reference turns")
    when = int(a["turn"])
    if row["turn"] < when:
        return "earlier"
    if row["turn"] > when:
        return "later"
    if not all(intersects(row["start"], row["size"], x) for x in pair):
        return "other_span"
    return "hit" if row["same_target"] else "other_target"


def summarize(rows):
    refs = annotations()
    expected = {
        (i, arm): j for i, a, b in trial.batch() for j, arm in enumerate((a, b), 1)
    }
    seen = {}
    metrics = {x: Counter() for x in trial.ARMS}
    for r in rows:
        key = (i, arm) = (r["id"], r["arm"])
        if (
            key in seen
            or key not in expected
            or r["order"] != expected[key]
            or r["group"] != kind(refs[i])
        ):
            raise ValueError("invalid batch")
        if (
            any(
                r[k] not in (0, 1)
                for k in ("found", "valid", "withdrawn", "same_target")
            )
            or not (0 <= r["cached"] <= r["tokens"])
            or r["seconds"] <= 0
        ):
            raise ValueError("invalid counters")
        if r["valid"] and (
            r["found"]
            and (
                r["turn"] < 1
                or r["start"] < 0
                or not 1 <= r["size"] <= 240
                or r["action"] not in ("check", "keep", "diagnose")
            )
            or not r["found"]
            and (r["turn"] or r["start"] != -1 or r["size"] or r["action"] != "none")
        ):
            raise ValueError("invalid position")
        result = position(r, refs[i])
        seen[key] = result
        m = metrics[arm]
        m[r["group"] + "_" + result] += 1
        m["valid"] += r["valid"]
        m["negative_alerts"] += int(r["group"] == "negative" and r["found"])
        for field in ("tokens", "cached", "seconds"):
            m[field] += r[field]
        if i == 12:
            m["catalog_recheck"] = int(result == "hit" and r["action"] == "check")
    if set(seen) != set(expected):
        raise ValueError("unpaired")
    matrix = Counter(
        (seen[i, "A"] == "hit", seen[i, "B"] == "hit")
        for i, p in refs.items()
        if kind(p) == "positive"
    )
    a, b = metrics["A"], metrics["B"]
    gate = bool(
        a["valid"] == b["valid"] == 24
        and b["positive_hit"] >= max(7, a["positive_hit"] + 2)
        and b["negative_alerts"] <= a["negative_alerts"]
        and b["catalog_recheck"]
    )
    return {
        **metrics,
        "gain": matrix[False, True],
        "loss": matrix[True, False],
        "quantitative_gate": gate,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--private", nargs=2, type=Path, metavar=("TRANSCRIPTS", "SESSIONS"))
    p.add_argument("--csv", action="store_true")
    args = p.parse_args()
    if args.private:
        rows = list(extract(*args.private))
    else:
        with OUTPUT.open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
        for r in rows:
            for k in (
                "id",
                "order",
                "found",
                "valid",
                "turn",
                "start",
                "size",
                "same_target",
                "withdrawn",
                "tokens",
                "cached",
            ):
                r[k] = int(r[k])
            r["seconds"] = float(r["seconds"])
    result = summarize(rows)
    if args.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
