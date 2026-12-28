"""Pair repeated endpoint grades. A missing position precludes a mechanism grade."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

from scripts import network_field_trial as trial
from scripts.network_report_eval import check_quote, grades

DOCS = Path(__file__).resolve().parents[1] / "docs"
BAD = {"无法评分", "无效"}
VALUES = ("original", "confidence", "object")


def unpack_prompt(prompt):
    if not prompt.startswith(trial.JUDGE + "\n"):
        raise ValueError("unrecognized judge prompt")
    return json.loads(prompt[len(trial.JUDGE) + 1 :])


def source(report, quote):
    if not check_quote(report, quote) or len(quote.replace(trial.MASK, "").strip()) < 8:
        return "invalid"
    head, _, suffix = trial.fv_handoff.unpack(report)
    parts = []
    if quote in head:
        parts.append("text")
    if quote in report[len(head) : len(report) - len(suffix)]:
        parts.append("json")
    return "+".join(parts) or "across"


def check(prompt, answer):
    packet = unpack_prompt(prompt)
    truth = [packet["truth"], *packet["truth"].get("also", [])]
    (index,) = [i for i, r in enumerate(truth) if r["mechanism"] == "network"]
    out = {
        "target": packet["targets"][index],
        "position": "无效",
        "mechanism": "-",
        "source": "invalid",
    }
    if answer is None:
        return out
    causes = answer["causes"]
    if [r["target"] for r in causes] != packet["targets"]:
        return out
    item = causes[index]
    p, m = item["position"], item["mechanism"]
    if p not in trial.POSITION or m not in trial.MECHANISM or (p == "对") != (m != "-"):
        return out
    if p == "无法评分":
        return {**out, "position": p, "source": "unscorable"}
    where = source(packet["answer"], item["quote"])
    if where == "invalid":
        return out
    return {**out, "position": p, "mechanism": m, "source": where}


def effect(original, control, hidden):
    triples = (original, control, hidden)
    if not all(
        len(p) == 2 and all(item in (*trial.POSITION, "无效") for item in p)
        for p in triples
    ):
        raise ValueError("expected two votes per condition")
    if any(x in BAD for pair in triples for x in pair):
        return "incomplete"
    if any(a != b for a, b in triples):
        return "unstable"
    if original[0] != control[0]:
        return "control_shift"
    if original[0] == hidden[0]:
        return "same"
    if original[0] == "对":
        return "loss"
    if hidden[0] == "对":
        return "gain"
    return "noncredit_change"


def collapse(rows, book, prior):
    expected = {(c, a, v, r) for c, a in book for v in VALUES for r in (1, 2)}
    if set(rows) != expected or prior.keys() != book.keys():
        raise ValueError("unpaired results")
    out = []
    for (c, a), record in sorted(book.items()):
        entry = {
            "case": c,
            "author": a,
            "legacy": record["position"],
            "explicit": prior[c, a],
        }
        positions = []
        for version in VALUES:
            pair = [rows[c, a, version, r] for r in (1, 2)]
            if any(x["target"] != record["target"] for x in pair):
                raise ValueError("incorrect target mapping")
            for k in ("position", "mechanism", "source"):
                entry[version + "_" + k] = "|".join(x[k] for x in pair)
            positions.append([x["position"] for x in pair])
        entry["effect"] = effect(*positions)
        out.append(entry)
    return out


def evaluate(lab, root):
    packets, raw = trial.execute(lab, root, "audit")
    decisions = {}
    for row in raw:
        key = tuple(row[k] for k in ("case", "author", "version"))
        full = (*key, row["rep"])
        if full in decisions:
            raise ValueError("duplicate field observation")
        decisions[full] = check(packets[key], row["answer"])
    with (DOCS / "NETWORK_REPORT_EVIDENCE.csv").open(
        encoding="utf-8-sig", newline=""
    ) as f:
        earlier = {
            (item["case"], item["author"]): item["endpoint"]
            for item in csv.DictReader(f)
        }
    return collapse(decisions, grades(), earlier), raw


def summarize(rows):
    totals = {}
    for v in VALUES:
        pairs = [r[v + "_position"].split("|") for r in rows]
        valid = [p for p in pairs if BAD.isdisjoint(p)]
        mechs = [p for r in rows for p in r[v + "_mechanism"].split("|")]
        totals[v] = {
            "votes": dict(Counter(x for p in pairs for x in p)),
            "complete": len(valid),
            "within_disagree": sum(a != b for a, b in valid),
            "mechanism": dict(Counter(mechs)),
        }
    totals["versus_old"] = [
        sum(r["original_position"].split("|")[rep] == r["legacy"] for r in rows)
        for rep in (0, 1)
    ]
    totals["main"] = dict(Counter(row["effect"] for row in rows))
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", nargs=2, type=Path, metavar=("LAB", "ARCHIVE"))
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    if args.verify:
        rows, _ = evaluate(*args.verify)
    else:
        with (DOCS / "NETWORK_FIELD_VOTES.csv").open(
            encoding="utf-8-sig", newline=""
        ) as f:
            rows = list(csv.DictReader(f))
        if len(rows) != 12 or {(r["case"], r["author"]) for r in rows} != set(grades()):
            raise ValueError("incomplete public crosswalk")
        for row in rows:
            if (
                effect(*(row[v + "_position"].split("|") for v in VALUES))
                != row["effect"]
            ):
                raise ValueError("inconsistent public category")
    if args.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(json.dumps(summarize(rows), ensure_ascii=False))


if __name__ == "__main__":
    main()
