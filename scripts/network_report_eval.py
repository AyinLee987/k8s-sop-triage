"""Check masked claim quotations before linking them to pre-filter source receipts."""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path

from scripts import network_report_trial as study
from scripts.harness_session import encode, get

GRADEBOOK = Path(__file__).resolve().parents[1] / "docs" / "CODEX_LIVE_V4_FULL.csv"
AUTHORS = study.secondary_review.AUTHORS
MARKERS = ("first", "second", "third")
UNRESOLVED = ("invalid", "split", "none")


def check_quote(report, q):
    return isinstance(q, str) and len(q.strip()) >= 8 and q in report


def extract(report, answer, category):
    if not answer:
        return "invalid", "", ""
    if category == "endpoint":
        q = answer["endpoint_quote"]
        subject = answer["endpoint"]
        if not q and subject == "":
            return "none", "", ""
        if subject in study.SOURCES[1:] and check_quote(report, q):
            return "claimed", subject, ""
        return "invalid", "", ""
    claim = answer[category]
    subject = claim["subject"]
    tags = [claim[k] for k in MARKERS]
    qs = [claim["q1"], claim["q2"], claim["q3"]]
    stance = claim["stance"]
    if (
        any(type(x) is not bool for x in tags)
        or stance not in study.STANCE
        or subject not in study.SOURCES
    ):
        raise ValueError("unexpected blind response")
    if stance == "没有":
        if subject or any(qs) or any(tags):
            return "invalid", "", ""
        return "none", "", ""
    if not subject or not qs[0] or not all(check_quote(report, q) for q in qs if q):
        return "invalid", "", ""
    tier = "bound" if all(tags) and stance in ("支持", "反证") else "lead"
    mask = "".join(str(int(t)) for t in tags)
    return tier, subject, stance + "-" + mask


def pair(report, answers, category):
    if len(answers) != 2:
        raise ValueError("expected two readings")
    a, b = [extract(report, v, category) for v in answers]
    if "invalid" in (a[0], b[0]):
        level = "invalid"
    elif (a[0], a[1], a[2].split("-")[0]) != (b[0], b[1], b[2].split("-")[0]):
        level = "split"
    else:
        level = a[0]
    target = a[1] if level not in UNRESOLVED else ""
    return level, target, "|".join("/".join(s for s in item if s) for item in (a, b))


def association(level, subject, votes, endpoint):
    """Descriptive only. Seeing the same object named does not entail causation."""
    if level != "bound":
        return ""
    polarity = votes.split("|")[0].split("/")[-1].split("-")[0]
    if not endpoint:
        where = "no_consensus_endpoint"
    else:
        where = "same" if subject == endpoint else "other"
    return where + ("_support" if polarity == "支持" else "_counter")


def blinded(papers, obs):
    reviews = {(r["case"], r["author"], r["rep"]): r["decision"] for r in obs}
    if len(reviews) != len(obs) or len(reviews) != len(papers) * 2:
        raise ValueError("incomplete readings")
    out = {}
    for key, doc in papers.items():
        answers = [reviews[key + (i,)] for i in (1, 2)]
        row = {}
        for cat in ("endpoint", *study.CATEGORIES):
            level, subject, readings = pair(doc["report"], answers, cat)
            row[cat] = level
            row[cat + "_subject"] = subject
            row[cat + "_votes"] = readings
            if cat != "endpoint":
                row[cat + "_link"] = association(
                    level, subject, readings, row["endpoint_subject"]
                )
                if level == "lead":
                    first, second = readings.split("|")
                    row[cat + "_mask_split"] = int(
                        first.split("-")[-1] != second.split("-")[-1]
                    )
                else:
                    row[cat + "_mask_split"] = None
        out[key] = row
    return out


def grades():
    rows = {}
    with GRADEBOOK.open(encoding="utf-8-sig", newline="") as stream:
        for g in csv.DictReader(stream):
            if g["case"] not in study.CASES:
                continue
            key = g["case"], AUTHORS[g["model"]]
            kinds = g["scenario"].split("+")
            positions = [i for i, k in enumerate(kinds, 1) if k.startswith("net_")]
            if key in rows or len(positions) != 1 or g["split"] != "learn":
                raise ValueError("mismatched source grade")
            idx = str(positions[0])
            rows[key] = {
                "target": g["target" + idx],
                "position": g["position" + idx],
                "mechanism": g["mechanism" + idx],
                "queries": int(g["queries"]),
                "errors": int(g["errors"]),
            }
    return rows


def calls(folder, grade):
    rows = [get(f) for f in sorted(folder.glob("[0-9][0-9].json"))]
    if [r["n"] for r in rows] != list(range(1, grade["queries"] + 1)):
        raise ValueError("query count or sequence mismatch")
    for r in rows:
        if not isinstance(r["op"], str) or not r["op"].strip():
            raise ValueError("bad operation")
        fields = ("digest", "lines", "bytes")
        if not any(k in r for k in fields):
            continue
        if not re.fullmatch("[a-f0-9]{64}", str(r.get("digest", ""))) or not all(
            type(r.get(k)) is int and r[k] >= 0 for k in ("lines", "bytes")
        ):
            raise ValueError("bad receipt")
    if sum("digest" not in r for r in rows) != grade["errors"]:
        raise ValueError("failed request count mismatch")
    return rows


def select(rows, service=None):
    if service is None:
        return [r for r in rows if r["op"] == "events"]
    if not service:
        raise ValueError("absent claimed target")

    def matched(op):
        args = op.split()
        return (
            len(args) in (2, 3)
            and args[0] == "logs"
            and (args[1] == service or args[1].startswith(service + "-"))
        )

    return [r for r in rows if matched(r["op"])]


def coverage(rows, prefix):
    if rows is None:
        total = ok = empty = failed = None
    else:
        total = len(rows)
        ok = sum("digest" in r for r in rows)
        empty = sum(r.get("lines") == 0 for r in rows)
        failed = total - ok
    return {
        prefix + "_" + k: v
        for k, v in zip(
            ("sent", "receipts", "empty", "fail"),
            (total, ok, empty, failed),
            strict=True,
        )
    }


def intersection(left, right):
    def keys(rows):
        return Counter((r["op"], r["digest"]) for r in rows if "digest" in r)

    return sum((keys(left) & keys(right)).values())


def joined(lab, root):
    papers, obs = study.execute(lab, root, "audit")
    annotations = blinded(papers, obs)
    book = grades()
    if book.keys() != annotations.keys():
        raise ValueError("incomplete crosswalk")
    selected = {}
    for entry in get(lab / "roster.json"):
        c = entry["case"]
        if c not in study.CASES:
            continue
        for model, seat in entry["seats"].items():
            key = (c, AUTHORS[model])
            if key in selected:
                raise ValueError("duplicate binding")
            records = calls(lab / "seats" / seat, book[key])
            target = book[key]["target"]
            original = get(lab / "reviews" / c / "final.json")[model]
            (legacy,) = [x for x in original["causes"] if x["expected"] == "network"]
            if any(
                legacy[f] != book[key][f] for f in ("target", "position", "mechanism")
            ) or not check_quote(papers[key]["report"], legacy["quote"]):
                raise ValueError("inconsistent network grade or quote")
            declared = annotations[key]["endpoint_subject"]
            selected[key] = {
                "events": select(records),
                "target_log": select(records, target),
                "claimed_log": select(records, declared) if declared else None,
            }
    rows = []
    for c, a in sorted(book):
        key = (c, a)
        other = (c, "sol" if a == "astra" else "astra")
        record = {"case": c, "author": a, **book[key]}
        for name, items in selected[key].items():
            record.update(coverage(items, name))
            if name != "claimed_log":
                record[name + "_matched_raw"] = intersection(
                    items, selected[other][name]
                )
        rows.append({**record, **annotations[key]})
    return rows


def summarize(rows):
    for w in ("sol", "astra"):
        group = [r for r in rows if r["author"] == w]
        yield (
            w,
            {
                cat: dict(Counter(r[cat] for r in group))
                for cat in (
                    "endpoint",
                    *study.CATEGORIES,
                    *(k + "_link" for k in study.CATEGORIES),
                )
            },
        )
        for kind in ("events", "target_log", "claimed_log"):
            found = [r for r in group if r[kind + "_sent"] is not None]
            yield (
                kind,
                dict(
                    known=len(found),
                    with_receipt=sum(r[kind + "_receipts"] > 0 for r in found),
                    with_nonempty=sum(
                        r[kind + "_receipts"] > r[kind + "_empty"] for r in found
                    ),
                    **{
                        f: sum(r[kind + "_" + f] for r in found)
                        for f in ("sent", "receipts", "empty", "fail")
                    },
                ),
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    rows = joined(args.lab, args.root)
    if args.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        for label, stats in summarize(rows):
            print(label, encode(stats))


if __name__ == "__main__":
    main()
