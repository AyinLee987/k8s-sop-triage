"""R384. Reconcile the proposed calls against paired spans and old decisions."""

from scripts import path_pairs as edges
from scripts import queue_score as old
from scripts import trace_duo as p

h, need = p.h, p.need
DOC = p.DOC.with_name("TRACE_DUO_RESULT.json")
DIGEST = "db6b8107a348fdab5fedc9ede6d5baa477714d9863f5d78b5004414109e773ed"


def support(rows, raw):
    counts = {(w, s, m): n for w, s, m, n in raw["groups"]}
    links = {(w, s, t, m): n for w, s, t, m, n, *_ in raw["pairs"]}
    reports = []
    for item in rows:
        s, t, m = (item[k] for k in ("source", "target", "method"))
        fractions = []
        for w in (0, 1):
            total = counts.get((w, s, m), 0)
            paired = links.get((w, s, t, m), 0)
            need(0 <= paired <= total)
            fractions.append([paired, total])
        reports.append(
            {
                "id": item["id"],
                "counts": fractions,
                "ok": all(a >= 30 and a * 5 >= b * 4 for a, b in fractions),
            }
        )
    return {
        "counts": reports,
        "supported": len(reports) == 2 and all(v["ok"] for v in reports),
    }


def score(group, method):
    usable = {k: x for k, x in group.items() if x["targets"][method]}
    hit = {k for k, r in group.items() if r["first"] == r["label"]}
    agree = {k for k, r in usable.items() if r["targets"][method] == r["first"]}
    correct = {k for k, r in usable.items() if r["targets"][method] == r["label"]}
    conflict = usable.keys() - agree
    gain = correct - hit
    loss = conflict & hit
    return {
        "n": len(group),
        "before": len(hit),
        "selected": sorted(usable),
        "correct": sorted(correct),
        "agree": sorted(agree),
        "conflict": sorted(conflict),
        "gain": sorted(gain),
        "loss": sorted(loss),
        "still_wrong": sorted(conflict - gain - loss),
        "after": len(hit) + len(gain) - len(loss),
    }


def collect():
    choices = p.verified()
    links = edges.verified()
    cases = old.verified()["score"]["cases"]
    need(cases.keys() == choices.keys() == links.keys())
    records = {}
    for k, c in cases.items():
        initial = c["first"]
        row = choices[k]
        records[k] = {
            "first": initial["service"],
            "label": c["service"],
            "dispatch": initial["dispatch"],
            "targets": row["targets"],
            "top_two": row["top_two"],
            **support(row["selected"], links[k]["normalized"]),
        }
    stats = {}
    for name in ("send", "hold", "all"):
        group = {
            k: v for k, v in records.items() if name == "all" or v["dispatch"] == name
        }
        stats[name] = {m: score(group, m) for m in p.METHODS}
    send = stats["send"]
    duo = send["duo"]
    evidence = [k for k in duo["selected"] if records[k]["supported"]]
    gains = sorted(set(duo["gain"]) & set(evidence))
    controls = sorted(k for k in evidence if records[k]["first"] == records[k]["label"])
    return {
        "source": p.DIGEST,
        "archive": old.DIGEST,
        "links": edges.DIGEST,
        "records": records,
        "stats": stats,
        "supported_gains": gains,
        "controls": controls,
        "model_test": len(gains) >= 2 and bool(controls),
        "better": not duo["loss"]
        and all(duo["after"] > send[m]["after"] for m in ("matched", "paired")),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj


if __name__ == "__main__":
    obj = verified()
    for method, row in obj["stats"]["send"].items():
        print(
            method,
            len(row["selected"]),
            len(row["gain"]),
            len(row["loss"]),
            row["after"],
        )
    print("eligible", obj["model_test"])
