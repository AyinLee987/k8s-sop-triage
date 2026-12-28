"""Pair mutually exclusive statements with alternatives in one FL diagnosis."""

from __future__ import annotations

import csv
import json
import random
import re
import sys
from pathlib import Path

from scripts import harness_session as h
from scripts import interface_reviewer as r
from scripts import redecision
from triage import trajectory

ROOT = Path(__file__).resolve().parents[1] / "docs"
TAGS = {
    "confidence_scope",
    "confidence_conflict",
    "mechanism_overlap",
    "mechanism_detail",
    "latency_boundary",
    "pod_container_scope",
}
TERM = re.compile("排除|不是|无关|唯一|只能|不可能|不会|不成立")
NONE = (-1, -1)
FIELDS = (
    "run",
    "root",
    "alt",
    "tag",
    "term",
    *(
        f"{s}_{k}"
        for s in ("a", "b")
        for k in ("label", "field", "left", "right", "begin", "end")
    ),
    "reference",
)


def corpus():
    items, finals = {}, {}
    for key, body in sorted(r.papers().items()):
        obj, state = trajectory._final_report({"result": body})
        if state != "complete":
            continue
        finals[key] = body
        h.safe(body)
        for i, cause in enumerate(obj["root_causes"]):
            items[key, i] = cause
    if (
        len(finals),
        len(items),
        sum(len(x["alternatives"]) for x in items.values()),
    ) != (20, 24, 32):
        raise ValueError("cohort changed")
    return finals, items


def tags(finals):
    out = {}
    for run, record in redecision._records():
        if run not in finals:
            continue
        for issue in trajectory.review(record)["findings"]:
            if issue["code"] in TAGS:
                section, index = issue["claim"].split(".")
                if section == "root_causes":
                    out.setdefault((run, int(index)), []).append(issue["code"])
    return out


def claims(cause):
    return {
        "cause": cause["cause"],
        "explains": cause["explains"],
        **{f"evidence.{i}": v for i, v in enumerate(cause["evidence"])},
    }


def span(text, quote):
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 180:
        return NONE
    left = text.find(quote)
    if left < 0 or left != text.rfind(quote):
        return NONE
    return left, left + len(quote)


def locate(item, index, vote):
    if type(index) is not int or not 0 <= index < len(item["alternatives"]):
        raise ValueError("alternative")
    label, field = vote["label"], vote["field"]
    if label in {"N", "U"}:
        if field or vote["claim"] or vote["open"]:
            raise ValueError("negative with citations")
        return (label, "", *NONE, *NONE)
    parts = claims(item)
    if field not in parts or label not in {"A", "B"}:
        raise ValueError("scope")
    a = span(parts[field], vote["claim"])
    b = span(item["alternatives"][index]["why_not_ruled_out"], vote["open"])
    return (label, field, *a, *b)


def order(records, seed):
    result = sorted(records)
    random.Random(2026122991 + seed).shuffle(result)
    return result


def votes(root, reader, items):
    assignments = order(items, "AB".index(reader))
    d = root / reader
    for n, k in enumerate(assignments, 1):
        if (d / f"{n:02}.json").read_bytes() != h.encode(items[k]).encode():
            raise ValueError("altered case")
    readings = {}
    for line in (d / "votes.jsonl").read_text("utf-8-sig").splitlines():
        v = json.loads(line)
        if type(v["id"]) is not int or not 1 <= v["id"] <= len(assignments):
            raise ValueError("record number")
        key = assignments[v["id"] - 1]
        slot = (*key, v["alt"])
        where = locate(items[key], v["alt"], v)
        if slot in readings or (where[0] in ("A", "B") and -1 in where[2:]):
            raise ValueError("duplicate or unbound")
        readings[slot] = where
    if len(readings) != sum(len(c["alternatives"]) for c in items.values()):
        raise ValueError("incomplete readings")
    return readings


def shared(a, b):
    if a[0] == b[0] == "N":
        return ("N", "", *NONE, *NONE)
    if a[:2] == b[:2] and a[0] in ("A", "B"):
        x, y = max(a[2], b[2]), min(a[3], b[3])
        z, w = max(a[4], b[4]), min(a[5], b[5])
        if 0 <= x < y and 0 <= z < w:
            return (*a[:2], x, y, z, w)
    return ("U", "", *NONE, *NONE)


def audit(root):
    finals, items = corpus()
    labels = tags(finals)
    a, b = (votes(root, reader, items) for reader in "AB")
    for (run, i), item in items.items():
        words = any(TERM.search(v) for v in claims(item).values())
        count = len(item["alternatives"])
        lead = (run, i)
        checks = "|".join(sorted(labels.get(lead, ())))
        if not count:
            empty = ("", "", *NONE, *NONE)
            yield (*lead, -1, checks, 0, *empty, *empty, "absent")
        for j in range(count):
            k = (*lead, j)
            yield (*k, checks, int(words), *a[k], *b[k], shared(a[k], b[k])[0])


if __name__ == "__main__":
    csv.writer(sys.stdout, lineterminator="\n").writerows(
        [FIELDS, *audit(Path(sys.argv[1]))]
    )
