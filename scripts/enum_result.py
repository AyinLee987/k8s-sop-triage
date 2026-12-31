"""R332. Reconcile field choices against masked reads and service labels after collection."""

from math import ceil
from statistics import median

from scripts import enum_packets as p
from scripts import enum_score as analysis
from scripts import priority_review_score as cost
from scripts import queue_score as previous

s, e, h, need = p.s, p.e, p.h, p.need
DOC = s.DOC / "ENUM_RESULTS.json"
DIGEST = "6abd25f23db615e1238c1c2df638bd57d3152f6cc3133231703de4134c682655"


def effort(summary, origin=None):
    part, times = summary["part"], summary["seconds"]
    need(list(times) == list(part["records"]) == list(part["jobs"]))
    chosen = {
        j: part["records"][j]
        for j, keys in part["jobs"].items()
        if origin is None or keys[1] == origin
    }
    values = sorted(times[j] for j in chosen)
    need(values and all(isinstance(v, (int, float)) and v >= 0 for v in values))
    return {
        **cost.costs(chosen),
        "median": round(median(values), 3),
        "p95": values[ceil(0.95 * len(values)) - 1],
    }


def explain(rows, truth, initial, score):
    """Identify first visible changes. No text-based adjustment to the measured score."""
    need(rows.keys() == truth.keys() == initial.keys())
    arms = score["all"]["sources"]
    details = {}
    for arm in e.ORIGINS:
        slots = {}
        for k in sorted(rows):
            old = initial[k]
            current = rows[k][arm]
            if not current or current["service"] is None:
                continue
            name = current["service"]
            a, b = current["votes"]
            target = truth[k]["service"]
            conflict = bool(a) and a == b and a != name
            if conflict or current["dispatch"] == "send" and name != target:
                slots[k] = {
                    "conflict": conflict,
                    "send": current["dispatch"] == "send",
                    "initial_hit": old["service"] == target if old else None,
                    "field_hit": name == target,
                    "preference_hit": a == target if a and a == b else None,
                    "changed": old["service"] != name if old else None,
                    "rule": bool(current["claim"]),
                }
        observed = [k for k, x in slots.items() if x["conflict"]]
        need(observed == arms[arm]["conflict_cases"])
        need(
            sum(v["send"] and not v["field_hit"] for v in slots.values())
            == arms[arm]["wrong_send"] - arms[arm]["invalid_send"]
        )
        details[arm] = slots
    return details


def stability(rows, truth, score):
    """Use tickets as units. Repeated agreement on a wrong direct choice is still wrong."""
    summary = {}
    for letter in ("A", "B"):
        seen = [
            set(score["all"]["sources"][letter + r]["conflict_cases"])
            for r in ("1", "2")
        ]
        same = valid = both_hit = one_hit = 0
        wrong = []
        for k, group in sorted(rows.items()):
            pair = [group[letter + r] for r in ("1", "2")]
            if any(not x or x["service"] is None for x in pair):
                continue
            valid += 1
            same += pair[0]["service"] == pair[1]["service"]
            hit = [x["service"] == truth[k]["service"] for x in pair]
            both_hit += all(hit)
            one_hit += sum(hit) == 1
            if not any(hit) and all(x["dispatch"] == "send" for x in pair):
                wrong.append(k)
        summary[letter] = {
            "n": len(rows),
            "both_valid": valid,
            "same_choice": same,
            "both_hit": both_hit,
            "one_hit": one_hit,
            "both_miss_valid": valid - both_hit - one_hit,
            "repeated_wrong_send": wrong,
            "either_conflict": sorted(seen[0] | seen[1]),
            "both_conflict": sorted(seen[0] & seen[1]),
        }
    return summary


def shared_comparisons(rows, sources):
    """Descriptive only. Keep loss of a readable recommendation visible."""
    result = {}
    for r in ("1", "2"):
        valid = {}
        conflict = {}
        for arm in ("A", "B"):
            label = arm + r
            valid[arm] = {
                k
                for k, group in rows.items()
                if (v := group[label]) is not None
                and v["service"] is not None
                and v["votes"][0]
                and v["votes"][0] == v["votes"][1]
            }
            need(len(valid[arm]) == sources[label]["comparable"])
            conflict[arm] = set(sources[label]["conflict_cases"])
            need(conflict[arm] <= valid[arm])
        matched = valid["A"] & valid["B"]
        result[r] = {
            "both": len(matched),
            "neither": len(rows) - len(valid["A"] | valid["B"]),
            "both_conflict": sorted(conflict["A"] & conflict["B"]),
            **{
                arm: {
                    "only": len(valid[arm] - matched),
                    "conflict_matched": sorted(conflict[arm] & matched),
                    "conflict_unmatched": sorted(conflict[arm] - matched),
                }
                for arm in ("A", "B")
            },
        }
    return result


def build(read):
    obj, before = p.verified()
    rows = p.link(obj, read["part"], before, e.verified()["services"])
    calls = effort(read)
    first, second = p.first(), obj["second"]
    usage = {a: effort(first if a[-1] == "1" else second, a) for a in e.ORIGINS}
    usage["read"] = calls
    for arm, v in usage.items():
        need(v["calls"] == (80 if arm == "read" else 90))
    previous.verified()
    old = h.get(previous.DOC)
    need(h.digest(old) == previous.DIGEST)
    truth = old["truth"]
    initial, _ = s.selection(s.inputs(), s.verified()["first"])
    score = analysis.score(rows, truth, reader_issues=sum(calls["issues"].values()))
    return {
        "usage": usage,
        "score": score,
        "details": explain(rows, truth, initial, score),
        "repeats": stability(rows, truth, score),
        "shared": shared_comparisons(rows, score["all"]["sources"]),
    }


def recover(root):
    data, _ = p.read(root)
    return {"source": p.DIGEST, "read": data, "results": build(data)}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["source"] == p.DIGEST)
    computed = build(data["read"])
    need(h.encode(computed) == h.encode(data["results"]))
    return computed


if __name__ == "__main__":
    result = verified()
    score = result["score"]
    for a, row in score["all"]["sources"].items():
        print(
            a,
            {
                k: row[k]
                for k in (
                    "n",
                    "hits",
                    "wrong_send",
                    "invalid",
                    "missing",
                    "comparable",
                    "conflict",
                    "reader_missing",
                    "split",
                )
            },
        )
    for group in ("all", "known", "other"):
        print(group, h.encode(score[group]["sign"]))
    print(h.encode(score["gate"]), score["advance"])
    print(h.encode(result["repeats"]))
    print(h.encode(result["usage"]))
