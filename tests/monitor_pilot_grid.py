"""R223. Rebuild and verify the pilot cohort without accessing any final report text."""

from __future__ import annotations

import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_restore_grid as grid

from scripts import cfs_pilot_visibility as pilot

p, need, h = grid.p, grid.need, grid.h


def check_template(record):
    sc = p.symptom_scope
    texts = [
        line[len(sc.MARKER) :]
        for line in sc._user_lines(record)
        if line.startswith(sc.MARKER)
    ]
    need(len(texts) == 1 and sc.match_summary(texts[0]).re is sc.SUMMARY)
    need(sc.monitor_bounds(record) and p.population_ranks.checked_counts(record))
    need(p.population_ranks.read(record)["legacy_possible"])


def audit(tokenizer):
    count = p.old.log_table_eval.local_tokenizer(tokenizer)
    out = {}
    for case, data in pilot.verified():
        outside = set()
        batches, plans, _ = p.plan(data, count, modes=("guarded",), outside=outside)
        at, prefix = batches[-1]
        check_template({"messages": prefix})
        case_data = grid.grid(prefix, plans["guarded"], outside=outside)
        need(len(case_data["pages"]) <= 8)
        actual = p.m.monitor_population.inspect(prefix)
        need(actual["state"] != "invalid" and actual["through_turn"] + 1 == at)
        n, c, r = case_data["states"][-1]
        need(
            actual.get("visible", 0) == n
            and actual.get("unaccounted_min", 0) == max(c, r)
        )
        if max(c, r):
            need((c, r) == (actual["count_min"], actual["rank_min"]))
        case_data["outside"] = sorted(outside)
        case_data["extended"] = len(case_data["pages"]) > 7
        out[case] = case_data
    need(len(out) == 18)
    return out


if __name__ == "__main__":
    need(len(sys.argv) == 2)
    data = audit(Path(sys.argv[1]))
    need(data == h.get(p.m.DOC / "MONITOR_PILOT_GRID.json"))
    print(h.digest(data))
