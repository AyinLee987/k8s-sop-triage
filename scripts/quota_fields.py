"""R434. Replay the first eligible HolmesGPT batch with progressively fewer field requirements."""

from collections import Counter, defaultdict

from scripts import quota_signal as original

source, h, need = original.source, original.h, original.require
DOC = original.DOC.with_name("QUOTA_FIELDS.json")
DIGEST = "1ed654d7f27e6164545e3c4b0e595a6d6f4256eba2d105e6ecaeaec04cb40b06"


def versions(rows, arm):
    need(arm in "ABC" and len(arm) == 1)
    by_id = defaultdict(dict)
    limits = defaultdict(set)
    for _, _, identity, fields in rows:
        record = by_id[identity]
        for k, v in fields.items():
            if v is None:
                continue
            if k == "limit":
                # Quality metadata, never used to select C.
                limits[identity].add(v)
                if arm == "C":
                    continue
            if record.setdefault(k, v) != v:
                return "conflict", None
    if len(by_id) != 2:
        return "versions", None
    if any("copies" not in v for v in by_id.values()):
        return "no_count", None
    (old, left), (new, right) = sorted(by_id.items(), key=lambda v: v[1]["copies"])
    if (left["copies"], right["copies"]) != (0, 1) or left["basis"] != right["basis"]:
        return "counts", None
    if arm != "C" and any("limit" not in x for x in (left, right)):
        return "no_limits", None
    timed = all("created" in v for v in (left, right))
    if timed and left["created"] >= right["created"]:
        return (
            "same_time" if left["created"] == right["created"] else "reversed_time"
        ), None
    adjacent = all("rev" in v for v in (left, right))
    if adjacent and left["rev"] + 1 != right["rev"]:
        return "nonadjacent", None
    if not (timed or adjacent):
        return "no_order", None
    if arm == "A" and left["limit"] <= right["limit"]:
        return "no_drop", None
    return "adjacent" if adjacent else "created", {
        "version": new,
        "missing": any(not limits[v] for v in (old, new)),
        "limit_conflict": any(len(limits[v]) > 1 for v in (old, new)),
    }


def blank():
    return {
        "visible": None,
        "names": [],
        "selected": None,
        "end": [],
        "lost": False,
        "miss_limit": [],
        "first": {},
        "batches": [],
    }


def update(form, turn, candidates):
    names = sorted(candidates)
    if names and form["visible"] is None:
        form.update(
            visible=turn,
            names=names,
            selected=names[0] if len(names) == 1 else None,
            miss_limit=[n for n in names if candidates[n]["missing"]],
            first=candidates,
        )
    if form["selected"] and form["selected"] not in names:
        form["lost"] = True
    if form["end"] != names:
        form["batches"].append([turn, names])
    form["end"] = names


def replay(record):
    metrics, rs = record["readings"], record["rs"]
    batches = sorted({r[0][2] for r in metrics + rs})
    result = {m: {a: blank() for a in "ABC"} for m in ("strict", "wide")}
    for turn in batches:
        grouped = defaultdict(list)
        for row in rs:
            if row[0][2] <= turn:
                grouped[row[1]].append(row)
        for a in "ABC":
            counts = Counter()
            candidates = {}
            for name, rows in sorted(grouped.items()):
                state, item = versions(rows, a)
                counts[state] += 1
                if not item:
                    continue
                hits = sorted(
                    pos[0]
                    for pos, n, identity, value, total, _ in metrics
                    if pos[2] <= turn
                    and n == name
                    and identity == item["version"]
                    and value
                    and total
                )
                if hits:
                    candidates[name] = {
                        **item,
                        "state": state,
                        "metric_request": hits[0],
                        "release_requests": sorted({r[0][0] for r in rows}),
                    }
            update(result["wide"][a], turn, candidates)
            update(
                result["strict"][a],
                turn,
                {n: v for n, v in candidates.items() if v["state"] == "adjacent"},
            )
            result["wide"][a]["end_states"] = dict(sorted(counts.items()))
    return {"turns": record["turns"], **result}


def collect():
    before = original.verified()
    cases = {}
    for key, record in source.verified().items():
        case = cases[key] = replay(record)
        for mode, earlier in (("strict", "adjacent"), ("wide", "paired")):
            old = before[key]["choices"][earlier] or blank()
            need(
                all(
                    case[mode]["A"][k] == old[k]
                    for k in ("visible", "names", "selected")
                )
            )
    return {"prior": original.DIGEST, "cases": cases}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data
