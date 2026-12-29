"""Audit the first claim and all three in the same frozen response. No model calls."""

from __future__ import annotations

import argparse
import csv
import json
import secrets
import sys
from collections import Counter
from pathlib import Path

from scripts import harness_session as h
from scripts import health_locator_eval as old
from scripts import health_scope_trial as trial

PAPER = old.OUTPUT.with_name("HEALTH_SCOPE_LOCATIONS.csv")
VOICES = ("a", "b")
FIELDS = (
    "turn",
    "quote",
    "symptom",
    "target",
    "excluded",
    "extent",
    "context_turn",
    "context_quote",
)


def entries(result):
    if not isinstance(result, dict) or result.keys() != set(trial.SLOTS):
        raise ValueError("expected three slots")
    found = []
    gap = False
    for key in trial.SLOTS:
        part = result[key]
        if (
            not isinstance(part, dict)
            or part.keys() != set(FIELDS)
            or any(
                type(part[k]) is not (int if k in ("turn", "context_turn") else str)
                for k in FIELDS
            )
        ):
            raise ValueError("invalid field")
        if not any(part.values()):
            gap = True
        elif gap:
            raise ValueError("nonempty field after padding")
        else:
            found.append({k: part[k] for k in FIELDS})
    return found


def anchor(paper, item):
    q = item["quote"]
    text = paper.get(str(item["turn"]), "")
    idx = text.find(q) if q else -1
    if idx >= 0 and text.find(q, idx + 1) >= 0:
        idx = -1
    turn = item["context_turn"]
    ctx = item["context_quote"]
    linked = (
        bool(
            0 < turn <= item["turn"] and ctx.strip() and ctx in paper.get(str(turn), "")
        )
        if ctx
        else turn == 0
    )
    filled = all(
        item[k].strip() for k in ("quote", "target", "symptom", "excluded", "extent")
    )
    return idx, bool(idx >= 0 and len(q) <= 240 and linked and filled)


def sessions(i, paper, study):
    for arm in trial.ARMS:
        s = old.read(study / f"{i:02}-{arm}", paper, arm, trial=trial)
        yield arm, s, entries(s["result"])


def pool(items):
    unique = {}
    for _, _, answers in items:
        for item in answers:
            unique[h.digest(item)] = item
    return unique


def pack(parent, study, output, ids):
    """Make equally presented, randomly ordered private packets with no arm or position."""
    papers = trial.frozen(parent)
    rng = secrets.SystemRandom()
    mapping = {}
    packets = {}
    for i in ids:
        options = pool(sessions(i, papers[i], study))
        token = secrets.token_hex(6)
        if not options:
            continue
        tags = list(options)
        rng.shuffle(tags)
        mapping[token] = i
        packets[token] = {"transcript": papers[i], "claims": [options[k] for k in tags]}
    output.mkdir()
    for token in sorted(mapping):
        h.put(output / (token + ".json"), packets[token])
    h.put(output.with_suffix(".key.json"), mapping)
    return len(mapping), sum(len(r["claims"]) for r in packets.values())


def judgments(packet, parsed):
    """Group numbers are local to each reader and article."""
    claims = packet["claims"]
    if not isinstance(parsed, list) or len(parsed) != len(claims):
        raise ValueError("incomplete review")
    for v in parsed:
        if (
            not isinstance(v, dict)
            or set(v) != {"verdict", "expanded", "group", "basis"}
            or v["verdict"] not in {"yes", "no", "uncertain"}
            or type(v["expanded"]) is not bool
            or (v["expanded"] and v["verdict"] != "no")
            or type(v["group"]) is not int
            or not 1 <= v["group"] <= len(claims)
            or not isinstance(v["basis"], str)
            or not v["basis"].strip()
        ):
            raise ValueError("invalid verdict")
    return {h.digest(c): v for c, v in zip(claims, parsed, strict=True)}


def reviewed(folder):
    """Read a blind packet set with a separate key and two locked verdict files."""
    keys = h.get(folder.with_suffix(".key.json"))
    reviews = {
        s: json.loads(folder.with_suffix(f".{s}.json").read_text(encoding="utf-8-sig"))
        for s in VOICES
    }
    if len(set(keys.values())) != len(keys) or any(
        set(r) != set(keys) for r in reviews.values()
    ):
        raise ValueError("missing verdicts")
    for token, i in keys.items():
        if len(token) != 12 or any(c not in "0123456789abcdef" for c in token):
            raise ValueError("invalid packet name")
        packet = h.get(folder / (token + ".json"))
        yield i, packet, {s: judgments(packet, reviews[s][token]) for s in VOICES}


def extract(parent, study, folders):
    papers = trial.frozen(parent)
    articles = {}
    for f in folders:
        for i, packet, v in reviewed(f):
            if i in articles or packet["transcript"] != papers[i]:
                raise ValueError("ambiguous or changed paper")
            articles[i] = (packet, v)
    labels = old.annotations()
    for i, first, second in trial.batch():
        corpus = papers[i]
        sets = list(sessions(i, corpus, study))
        wanted = pool(sets)
        if wanted:
            if i not in articles:
                raise ValueError("missing review")
            packet, grades = articles[i]
            if len(packet["claims"]) != len(wanted) or any(
                g.keys() != wanted.keys() for g in grades.values()
            ):
                raise ValueError("dropped or altered candidate")
        elif i in articles:
            raise ValueError("unexpected packet")
        for arm, sess, answers in sets:
            use = sess["usage"]
            base = {
                "id": i,
                "arm": arm,
                "order": 1 if arm == first else 2,
                "seconds": sess["seconds"],
                "tokens": use["input_tokens"] + use["output_tokens"],
                "cached": use["cached_input_tokens"],
                "receipt": h.digest(sess),
            }
            for pos, x in enumerate(answers or [None], 1):
                if x is None:
                    item = {
                        "rank": 0,
                        "claim": "",
                        "turn": 0,
                        "start": -1,
                        "size": 0,
                        "valid": 1,
                        "same_target": 0,
                    }
                else:
                    start, valid = anchor(corpus, x)
                    item = {
                        "rank": pos,
                        "claim": h.digest([i, x]),
                        "turn": x["turn"],
                        "start": start,
                        "size": len(x["quote"]),
                        "valid": int(valid),
                        "same_target": int(
                            old.kind(labels[i]) == "positive"
                            and old.mentions(i, x["target"])
                        ),
                    }
                for name in VOICES:
                    r = grades[name][h.digest(x)] if x else None
                    item[name] = r["verdict"] if r else ""
                    item[name + "_expanded"] = int(r["expanded"]) if r else 0
                    item[name + "_group"] = r["group"] if r else 0
                yield {**base, **item}


def split(rows):
    groups = {(i, arm): [] for i, _, _ in trial.batch() for arm in trial.ARMS}
    for r in rows:
        group = (r["id"], r["arm"])
        if group not in groups or type(r["rank"]) is not int:
            raise ValueError("unknown record")
        groups[group].append(r)
    for i, a, b in trial.batch():
        for order, k in enumerate((a, b), 1):
            items = groups[i, k]
            if not 1 <= len(items) <= 3 or [r["rank"] for r in items] not in (
                [0],
                list(range(1, len(items) + 1)),
            ):
                raise ValueError("missing, reordered or duplicate output")
            for r in items:
                if (
                    r["order"] != order
                    or not 0 <= r["cached"] <= r["tokens"]
                    or not r["seconds"] > 0
                    or any(
                        r[f] != items[0][f]
                        for f in ("tokens", "cached", "seconds", "receipt")
                    )
                    or any(
                        r[f] not in (0, 1)
                        for f in ("valid", "same_target", "a_expanded", "b_expanded")
                    )
                ):
                    raise ValueError("inconsistent metadata")
                if not r["rank"]:
                    if (
                        r["start"] != -1
                        or r["valid"] != 1
                        or any(
                            r[f]
                            for f in (
                                "claim",
                                "turn",
                                "size",
                                "same_target",
                                "a",
                                "b",
                                "a_group",
                                "b_group",
                                "a_expanded",
                                "b_expanded",
                            )
                        )
                    ):
                        raise ValueError("invalid empty response")
                    continue
                if r["valid"] and (
                    not 1 <= r["size"] <= 240 or r["turn"] <= 0 or r["start"] < 0
                ):
                    raise ValueError("invalid excerpt")
                for s in VOICES:
                    if (
                        r[s] not in {"yes", "no", "uncertain"}
                        or not 1 <= r[s + "_group"] <= 6
                        or (r[s + "_expanded"] and r[s] != "no")
                    ):
                        raise ValueError("invalid review")
    return groups


def agreed(r):
    if not r["valid"] or r["a"] == r["b"] == "no":
        return "rejected"
    if r["a"] == r["b"] == "yes":
        return "supported"
    return "disputed"


def check(items, pair):
    """Keep order. Never earn a second hit if either reader sees the same claim twice."""
    result = Counter()
    seen = {s: set() for s in VOICES}
    reference = []
    for r in items:
        if not r["rank"]:
            continue
        result["read"] += 1
        result["invalid"] += 1 - r["valid"]
        result["expanded"] += int(r["a_expanded"] and r["b_expanded"])
        verdict = agreed(r)
        result[verdict] += 1
        if verdict == "supported":
            if all(r[s + "_group"] not in seen[s] for s in VOICES):
                result["distinct"] += 1
            for s in VOICES:
                seen[s].add(r[s + "_group"])
        if old.position({**r, "found": 1}, pair) == "hit":
            reference.append(r["rank"])
            if verdict == "supported":
                result["verified_anchor"] = 1
    result["located"] = int(bool(reference))
    return result


def summarize(rows):
    groups = split(rows)
    labels = old.annotations()
    summary = {}
    for arm in trial.ARMS:
        cut = Counter()
        full = Counter()
        gains = []
        calls = Counter()
        for i, pair in labels.items():
            items = groups[i, arm]
            one = check(items[:1], pair)
            three = check(items, pair)
            cut.update(one)
            full.update(three)
            for k in ("tokens", "cached", "seconds"):
                calls[k] += items[0][k]
            if three["distinct"] > one["distinct"]:
                gains.append(i)
            if i == 12:
                catalog = bool(not one["verified_anchor"] and three["verified_anchor"])
        summary[arm] = {
            "first": dict(cut),
            "all": dict(full),
            "extra_in": gains,
            "catalog_added": catalog,
            "resources": dict(calls),
            "extend": len(gains) >= 2
            and catalog
            and 12 in gains
            and full["rejected"] - cut["rejected"] <= 1
            and full["expanded"] == cut["expanded"],
        }
    a, b = (Counter(summary[k]["all"]) for k in trial.ARMS)
    summary["prefer_B_at_three"] = (
        b["distinct"] >= a["distinct"]
        and b["rejected"] <= a["rejected"]
        and (b["distinct"] > a["distinct"] or b["rejected"] < a["rejected"])
    )
    return summary


def load():
    with PAPER.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in r:
            if k == "seconds":
                r[k] = float(r[k])
            elif k not in ("arm", "claim", "receipt", "a", "b"):
                r[k] = int(r[k])
    return rows


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--private", type=Path, nargs="+", help="originals study packets..."
    )
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.private:
        if len(args.private) < 3:
            cli.error(
                "supply originals, study and at least one judged packet directory"
            )
        rows = list(extract(*args.private[:2], args.private[2:]))
    else:
        rows = load()
    stats = summarize(rows)
    if args.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
