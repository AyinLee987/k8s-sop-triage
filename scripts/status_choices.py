"""R336. Record status provenance and service priorities before scoring."""

from collections import Counter

from scripts import status_archive as a
from scripts import status_rank as ranking

h, need = a.h, a.need
DOC = a.DOC.with_name("STATUS_RANKS.json")
DIGEST = "a4d5a3f9b89f23a640bf0fe866485033230c4572981c30cd3b94d6f7bdaeb5ab"


def summarize(rows):
    types = Counter()
    counts = [Counter(), Counter()]
    codes = [Counter(), Counter()]
    changed = Counter()
    for item in rows.values():
        chart = item["tools"]
        types[chart["read_type"], chart["type"]] += 1
        for side, record in enumerate(chart["counts"]):
            total = counts[side]
            codes[side].update(dict(record["codes"]))
            for name in ("n", "legacy", "explicit", "missing", "unknown"):
                if record[name] is not None:
                    total[name] += record[name]
            total["invalid"] += item["children"]["invalid"][side]
            for entry in item["children"]["services"].values():
                s = entry[side]
                total["eligible_errors"] += s["main"][1]
                total["retained"] += s["main"][2]
                for field in (
                    "no_child_n",
                    "no_child_err",
                    "unknown_child_n",
                    "unknown_child_err",
                ):
                    total[field] += s[field]
            for key in ("A", "B"):
                group = [row[2 + side] for row in chart[key] if row[2 + side]]
                total["shown_errors_" + key] += sum(r[1] or 0 for r in group)
                total["shown_unknown_" + key] += sum(r[2] for r in group)
        left, right = chart["A"], chart["B"]
        need(left and right)
        changed["top_service"] += left[0][0] != right[0][0]
        changed["top_operation"] += left[0][:2] != right[0][:2]
        changed["order"] += [r[:2] for r in left] != [r[:2] for r in right]
        changed["set"] += {tuple(r[:2]) for r in left} != {tuple(r[:2]) for r in right}
        changed["display"] += left != right
    return {
        "types": [[x, y, n] for (x, y), n in sorted(types.items())],
        "counts": [dict(t) for t in counts],
        "histograms": [[[v, n] for v, n in sorted(t.items())] for t in codes],
        "changed": dict(changed),
    }


def build():
    rows = a.verified()
    choices = {
        k: {
            **{mode: entry["tools"][mode][0][0] for mode in ("A", "B")},
            **ranking.rank(entry["children"]["services"]),
        }
        for k, entry in rows.items()
    }
    return {"source": a.DIGEST, "audit": summarize(rows), "choices": choices}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and h.encode(build()) == h.encode(data))
    return data
