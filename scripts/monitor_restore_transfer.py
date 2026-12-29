"""R223. Blinded transfer on the 18 R194 pilot histories, preserving the R222 control."""

from __future__ import annotations

import argparse
from collections import Counter

from scripts import monitor_restore_score as score

trial = score.trial
h, require = trial.h, trial.require
GRID = trial.ROOT / "MONITOR_PILOT_GRID.json"
DOC = trial.ROOT / "MONITOR_PILOT_RESTORE.json"
SEED = 2026123223
LOCK = "3c2034b87530f25b0943cb74dea36b0a7903898731f07285f2e9e48a1d7f8fbe"
DIGEST = "02992c26b4a9243071ee6a5fa5ead4f24b3e9778c7b3ab0ade180c359997410b"


def archive():
    data = h.get(GRID)
    require(
        h.digest(data)
        == "e935cad872e6e9c400fb3bf8146dc1430082166ee281f2bfae89ddb8fa21f01b"
    )
    return data


def prepare():
    return trial.design(archive(), SEED)


def recover(base):
    jobs, packets, lock = prepare()
    require(
        lock == LOCK and {f.name for f in base.iterdir() if f.is_dir()} == set(jobs)
    )
    return {k: trial.session(base / k, packets[k], audit=True) for k in jobs}


def alternative(case, checkout=False, feedback=False):
    """When a tie remains, keep original request order."""
    states = case["states"]
    pages = case["pages"]
    order = sorted(
        range(len(pages)), key=lambda i: (-pages[i][8] if checkout else 0, -pages[i][2])
    )
    mask = 0
    for i in order[:2]:
        if feedback and score.goal(states[mask]) == score.goal(states[-1]):
            break
        mask |= 1 << i
    return mask


def split(cases, jobs, rows):
    selected = {key: pair for key, pair in jobs.items() if pair[0] in cases}
    report = score.paired(cases, selected, {k: rows[k] for k in selected})
    groups = report["groups"]
    for name, c, f in [("large_feedback", False, True), ("checkout", True, False)]:
        groups[name] = {part: Counter() for part in ("damaged", "unchanged")}
        for d in cases.values():
            states = d["states"]
            part = "damaged" if states[0][1:] != states[-1][1:] else "unchanged"
            mask = alternative(d, c, f)
            groups[name][part].update(
                score.describe(d, mask, None, simulated=True), uses=int(bool(mask))
            )
    # A single matching case would otherwise serialize some Counter values as booleans.
    for group in groups.values():
        for stats in group.values():
            for key, value in stats.items():
                if type(value) is bool:
                    stats[key] = int(value)
    return report


def summary(rows):
    cases = archive()
    jobs, _, sign = prepare()
    require(sign == LOCK and jobs.keys() == rows.keys())
    primary = {k: d for k, d in cases.items() if not d["extended"]}
    groups = {
        tag: {k: d for k, d in primary.items() if k.startswith(tag)}
        for tag in ("FL", "FV")
    }
    groups["primary"] = primary
    groups["strict"] = {k: d for k, d in primary.items() if not d["outside"]}
    groups["outside"] = {k: d for k, d in primary.items() if d["outside"]}
    groups["extended"] = {k: d for k, d in cases.items() if d["extended"]}
    return {name: split(group, jobs, rows) for name, group in groups.items()}


if __name__ == "__main__":
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    opt = parser.parse_args()
    rows = h.get(DOC)
    require(h.digest(rows) == DIGEST)
    if opt.runs:
        require(h.digest(recover(opt.runs.resolve())) == DIGEST)
    print(h.encode(summary(rows)))
