"""R215. Compare decision-only and full handoffs without conflating retrieval with claims."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import probe_draft_trial as trial

h, pages, require = trial.h, trial.pages, trial.require
DOC = pages.DOC.with_name("PROBE_DRAFT.json")
SIGN = "6d85607f19faba7ca3506d9415de85caf5d9ef1f59cf149fa9903f7458a05985"
LITERAL = "订单全部超时"


def recover(folder):
    jobs, data, sign = trial.prepare()
    require(sign == SIGN == h.get(folder / "freeze.json"))
    rows = {
        k: trial.session(folder / k, data[k], a, audit=True)
        for k, (_, a, _) in jobs.items()
    }
    require(h.digest(rows) == h.digest(h.get(folder / "summary.json")))
    return rows


def occurrences(i, answer):
    if answer is None:
        return {}
    lanes = trial.base.t.aliases(i)[0]
    return {
        lane: n
        for f, lane in zip(pages.old.LANES, lanes, strict=True)
        if (n := answer[f]["why"].count(LITERAL))
    }


def delta(cells):
    by_window = {
        a: {i: v for (i, arm, _), v in cells.items() if arm == a} for a in trial.ARMS
    }
    full, brief = by_window["G"], by_window["M"]
    changes = {"gain": [], "loss": [], "different": [], "unpaired": []}
    for i in sorted(full):
        a, b = full[i], brief[i]
        p, q = (v["trace"]["first"] == "P" for v in (a, b))
        if p != q:
            changes["loss" if p else "gain"].append(i)
        if a["issue"] or b["issue"]:
            changes["unpaired"].append(i)
            continue
        for lane in "AB":
            x, y = a["choices"][lane], b["choices"][lane]
            if x != y:
                changes["different"].append([i, lane, x, y])
    return changes


def summary(rows):
    jobs, _, sign = trial.prepare()
    require(sign == SIGN and jobs.keys() == rows.keys())
    refs = trial.base.t.snap.report()
    cells = {}
    stats = {a: Counter() for a in trial.ARMS}
    for k, (i, a, m) in jobs.items():
        r = rows[k]
        view = pages.grade(i, "G", m, r, refs[i - 2])
        hits = occurrences(i, r["answer"])
        cells[i, a, m] = {**view, "literal": hits, "slot": k}
        stat = stats[a]
        stat["literal_reports"] += bool(hits)
        stat["literal_lanes"] += len(hits)
        stat["literal_mentions"] += sum(hits.values())
        if u := r["usage"]:
            stat["input"] += u["tokens"] - u["output"]
            stat["cached"] += u["cached"]
            stat["output"] += u["output"]
            stat["with_usage"] += 1
        stat["size"] += r["size"]
    for a, v in stats.items():
        for m in trial.base.MENUS:
            v.update(pages.tally(cells, a, m))
    return {
        "counts": stats,
        "changes": delta(cells),
        "end_split": all(v["first_P"] == 12 and v["hit"] == 18 for v in stats.values()),
        "windows": [
            dict(window=i, arm=a, menu=m, **v) for (i, a, m), v in cells.items()
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    raw = h.get(DOC)
    require(
        h.digest(raw)
        == "eb79fcb3ec599b550b257ff806bc6c86dce3d76ba9e199fcd28e43fb97eb95af"
    )
    if args.runs:
        require(h.digest(recover(args.runs.resolve())) == h.digest(raw))
    print(h.encode(summary(raw)))
