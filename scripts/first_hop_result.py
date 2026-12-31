"""R398. Keep late evidence separate from the first-hop handoff reminder."""

from collections import Counter

from scripts import dependency_guard_result as prior
from scripts import first_hop_archive as t
from scripts import first_hop_score as s

h, need = t.h, t.need
DOC = t.DOC.with_name("FIRST_HOP_RESULT.json")
DIGEST = "3d78b0a70a72b2f43328930ddd06c927f5420e227e09398e404be398288e46ce"


def coverage(events):
    windows = {}
    for w in t.hop.WINDOWS:
        summary = Counter()
        moves = Counter()
        for e in events.values():
            summary.update(e["windows"][w])
            moves.update(e["changes"].get(w, {}))
        windows[w] = {"states": dict(summary), "changes": dict(sorted(moves.items()))}
    controls = [c for x in events.values() for c in x["controls"]]
    return {
        "n": len(events),
        "votes": sum(e["total"] for e in events.values()),
        "signals": {
            signal: sorted(k for k, x in events.items() if x[signal])
            for signal in s.SIGNALS
        },
        "controls": {
            "groups": len(controls),
            "none": sum(c["n"] == 0 for c in controls),
            "small": sum(0 < c["n"] < 10 for c in controls),
            "pass": sum(c["pass"] for c in controls),
        },
        "windows": windows,
    }


def collect():
    events = t.verified()
    before = prior.verified()["rows"]
    scores = s.score(events, before)
    for r in before.values():
        need(r["new"] == events[r["case"]]["pick"])
    return {
        "sources": [t.DIGEST, prior.DIGEST],
        "coverage": {
            group: coverage({k: x for k, x in events.items() if k.startswith(group)})
            for group in ("q", "u")
        },
        "score": scores,
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    print(verified()["coverage"])
