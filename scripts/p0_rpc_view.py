"""Build a portable read-only replay from the redacted CSV and pinned measurements."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from scripts.p0_reachability import compatible, diagnose
from scripts.p0_rpc_cards import inputs, truth
from scripts.p0_rpc_trial import MENU, POSITIONS
from triage.interval_coverage import longest_gap


def check(ok):
    if not ok:
        raise ValueError("unexpected or inconsistent public trace")


def replay(rows):
    records = inputs()
    references = truth()
    cases = []
    for (obs, cards), ref in zip(records, references, strict=True):
        times = [(r["send"], r["done"]) for r in obs["pair"]]
        gap = longest_gap(times, cards["callbacks"], same_clock=True, complete=True)
        cases.append(
            {
                "elapsed": [r["elapsed"] for r in obs["pair"]],
                "long": obs["new_gap"],
                "duration": {
                    "callbacks": None if gap is None else round(gap, 3),
                    "direct": cards["direct"]["elapsed"],
                    "peak": cards["peak"],
                },
                "mode": ref["mode"],
                "zone": ref["zone"],
                "branches": {},
            }
        )
    for r in rows:
        i = int(r["sample"])
        check(0 <= i < len(cases) and str(i) == r["sample"])
        item = cases[i]
        obs, cards = records[i]
        start = r["first"]
        check(start in (*MENU, "stop") and start not in item["branches"])
        check(
            r["free"] in ("0", "1")
            and (start != "stop" or (r["free"] == "1" and not r["second"]))
        )
        reads = [x for x in (start, r["second"]) if x and x != "stop"]
        check(r["second"] in (*MENU, "") and r["predicted"] in POSITIONS)
        check(r["mode"] == item["mode"] and r["zone"] == item["zone"])
        diag = diagnose(obs, cards, reads, r["keep"])
        check(all(diag[k] == r[k] for k in ("actual", "visible", "available")))
        check(
            str(len(reads)) == r["used"] and r["possible"] == " ".join(diag["possible"])
        )
        check(r["reachable"] == " ".join(str(int(b)) for b in diag["reachable"]))
        allowed = [
            "".join(sorted(compatible(obs, cards, reads[:j])))
            for j in range(len(reads) + 1)
        ]
        check(allowed[0] == r["initial_candidates"])
        if r["free"] == "1":
            check("free" not in item)
            item["free"] = start
        item["branches"][start] = {
            "reads": reads,
            "allowed": allowed,
            "keep": r["keep"],
            "prediction": r["predicted"],
            "actual": diag["actual"],
            "visible": diag["visible"],
            "possible": diag["possible"],
            "reachable": diag["reachable"],
        }
    check(all(set(MENU) <= set(c["branches"]) and "free" in c for c in cases))
    return cases


def content(rows, *, fragment=False):
    template = Path(__file__).with_name("p0_rpc_view.html").read_text(encoding="utf-8")
    body = json.dumps(replay(rows), ensure_ascii=True, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    check(template.count("%%REPLAY%%") == 1)
    rendered = template.replace("%%REPLAY%%", body)
    if fragment:
        return rendered
    wrapper = Path(__file__).with_name("p0_rpc_page.html").read_text(encoding="utf-8")
    check(wrapper.count("<!--REPLAY-->") == 1)
    return wrapper.replace("<!--REPLAY-->", rendered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fragment", action="store_true")
    args = parser.parse_args()
    with args.csv.open(encoding="utf-8-sig", newline="") as f:
        text = content(csv.DictReader(f), fragment=args.fragment)
    with args.out.open("x", encoding="utf-8", newline="\n") as f:
        f.write(text)


if __name__ == "__main__":
    main()
