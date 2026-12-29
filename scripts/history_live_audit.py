"""Read-only audit of R201. Requires the private archives, never contacts the cluster."""

import argparse
from pathlib import Path

from scripts import history_live_cut as cutoff
from scripts import history_live_receipts as receipts
from scripts import history_live_score as score
from scripts import history_live_sessions as sessions

h, require = score.h, score.require


def recover(lab, runs):
    lab, runs = lab.resolve(), runs.resolve()
    observations = receipts.verify(lab)
    results = sessions.run_all(lab, runs, run=False)
    require(results == h.get(runs / "outputs.json"))
    release = h.get(lab / "closed.json")
    require(release == {"recovered": 2, "original_unchanged": 15, "temporary_nodes": 0})
    return {"observations": observations, "sessions": results, "close": release}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--runs", type=Path, required=True)
    args = p.parse_args()
    data = recover(args.lab, args.runs)
    require(data == h.get(score.ROOT / "HISTORY_LIVE.json"))
    require(
        cutoff.verify(args.lab.resolve())
        == {
            "whole": {
                "offset_ms": 166000,
                "requests": 468,
                "orders": 16,
                "different": ["cart_get_2xx", "requests"],
            },
            "reported": {
                "offset_ms": 165900,
                "requests": 466,
                "orders": 16,
                "different": [],
            },
        }
    )
    print(h.encode(score.summarize(data["sessions"])["cost"]))


if __name__ == "__main__":
    main()
