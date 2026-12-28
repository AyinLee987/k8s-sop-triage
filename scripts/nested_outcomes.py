"""Check the public two-screen ledger against only the visible timing pages."""

import csv
import json
import re
from collections import Counter
from pathlib import Path

from scripts import nested_decisions as d

SHEET = Path(__file__).resolve().parents[1] / "docs" / "NESTED_DECISIONS.csv"


def read():
    with SHEET.open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def group(rows):
    counts = Counter()
    failed = set()
    for r in rows:
        counts["planned"] += 1
        counts["tokens"] += int(r["tokens"] or 0)
        if r["first"] == "invalid":
            if any(
                r[k] != "invalid"
                for k in ("second", "review", "early", "fields", "stage", "marked")
            ):
                raise ValueError("partial invalid outcome")
            counts["invalid"] += 1
            continue
        first, second, review = (r[k] for k in ("first", "second", "review"))
        if not all(re.fullmatch(r"[LS?]{3}", s) for s in (first, second, review)):
            raise ValueError("bad judgment")
        refs = (r["view1"], r["view2"])
        when, fields = d.localize(first, second, refs)
        leg = int(r["stage"])
        selected = r["marked"]
        if (
            leg not in range(3)
            or not selected
            or not re.fullmatch(r"-|c?l?o?", selected)
        ):
            raise ValueError("bad self-attribution")
        if (int(r["early"]), r["fields"]) != (when, fields):
            raise ValueError("changed first breach")
        counts["valid"] += 1
        for name, x, y in (
            ("first", first, refs[0]),
            ("second", second, refs[1]),
            ("review", review, refs[1]),
        ):
            counts[name + "_exact"] += int(x == y)
            counts[name + "_unsupported"] += int(d.errors(x, y) != "-")
            counts[name + "_omission"] += int(
                any(a == "?" and b != "?" for a, b in zip(x, y, strict=True))
            )
        if when:
            failed.add(r["request"])
            counts["with_error"] += 1
            counts["first_at_" + str(when)] += 1
            counts["stage_hit"] += int(leg == when)
            counts["intersects"] += int(
                leg == when and bool(set(fields) & set(selected))
            )
            counts["all_fields"] += int(leg == when and fields == selected)
            counts["resolved"] += int(review == refs[1])
        else:
            counts["clean"] += 1
            counts["false_alarm"] += int(leg != 0 or selected != "-")
        counts["corrected"] += int(second != refs[1] and review == refs[1])
        counts["regressed"] += int(second == refs[1] and review != refs[1])
        if refs[0] != refs[1]:
            counts["newly_resolvable"] += 1
            counts["clean_resolution"] += int(first == refs[0] and second == refs[1])
    counts["distinct_error_requests"] = len(failed)
    return dict(counts)


def summarize(rows):
    data = d.material()
    if len(rows) != len(data) or set(data) != {
        (int(r["request"]), r["link"]) for r in rows
    }:
        raise ValueError("missing paired session")
    for r in rows:
        key = int(r["request"]), r["link"]
        if (r["view1"], r["view2"]) != d.reference(*data[key]):
            raise ValueError("different visible evidence")
        if not re.fullmatch("[0-9a-f]{64}", r["digest"]):
            raise ValueError("missing receipt")
    if len({r["digest"] for r in rows}) != len(rows):
        raise ValueError("reused transcript")
    return {
        "all": group(rows),
        **{
            name: group([r for r in rows if r["link"] == name])
            for name in ("bound", "unbound")
        },
    }


if __name__ == "__main__":
    print(json.dumps(summarize(read()), indent=2))
