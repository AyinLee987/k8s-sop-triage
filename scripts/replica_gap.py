"""R327. Locate a missing projection in a visible batch without reading a verdict."""

from collections import defaultdict

from scripts import quota_signal as signal

src, h, require = signal.source, signal.h, signal.require
DOC = src.DOC.with_name("REPLICA_GAP.json")
DIGEST = "12925e0a6108903440e46abcbc1ced3717a78d7a495a8909a971e4ffe957c4fd"
MODES = ("drop", "metric", "alone", "wide_drop", "wide_metric", "wide_alone")


def versions(rows):
    """Exactly two consistent templates, irrespective of replica counts."""
    by_id = defaultdict(dict)
    for _, _, identity, values in rows:
        info = by_id[identity]
        for key, value in values.items():
            if value is not None and info.setdefault(key, value) != value:
                return None
    if len(by_id) != 2 or any("limit" not in row for row in by_id.values()):
        return None
    return by_id


def ordered_drop(pair):
    if all("rev" in item for item in pair.values()):
        sort_by = "rev"
    elif all("created" in item for item in pair.values()):
        sort_by = "created"
    else:
        return None
    (old, a), (new, b) = sorted(pair.items(), key=lambda x: x[1][sort_by])
    if sort_by == "rev" and a["rev"] + 1 != b["rev"]:
        return None
    if "created" in a and "created" in b and a["created"] >= b["created"]:
        return None
    if a["limit"] <= b["limit"]:
        return None
    return {
        "order": sort_by,
        "old": old,
        "new": new,
        "limits": [a["limit"], b["limit"]],
    }


def request_index(data, meta):
    by_id = {r["pos"][0]: r for r in meta}
    require(len(by_id) == len(meta))
    linked = defaultdict(list)
    for pos, _, _, fields in data["rs"]:
        require(pos[0] in by_id and by_id[pos[0]]["pos"] == pos)
        if fields["copies"] is not None:
            require(fields["basis"] in by_id[pos[0]]["columns"])
        linked[pos[0]].append(fields["copies"])
    for j, q in by_id.items():
        pos = q["pos"]
        require(j > 0 and 0 < pos[1] < pos[2] == pos[1] + 1 <= data["turns"])
        require(set(q["columns"]) <= {"spec", "status"})
        require(type(q["simple"]) is bool)
        require(
            type(q["filter_only"]) is bool and not (q["columns"] and q["filter_only"])
        )
        require(0 <= q["unparsed"] <= q["counts"] <= q["rows"])
        require(q["counts"] == 0 or q["columns"])
        require(len(linked[j]) <= q["rows"])
        require(sum(c is not None for c in linked[j]) <= q["counts"] - q["unparsed"])
        require(
            len(linked[j]) < q["rows"]
            or sum(c is not None for c in linked[j]) == q["counts"] - q["unparsed"]
        )
    require(sum(q["rows"] for q in meta) == len(data["rs"]) + data["unknown"])
    return by_id


def first_projection(rows, pair, lookup):
    """Distinguish the request that could carry both counts from its whole batch."""
    limits = defaultdict(set)
    for pos, _, identity, item in rows:
        if item["limit"] is not None:
            limits[pos[0]].add(identity)
    togethers = sorted(j for j, ids in limits.items() if ids == set(pair))
    requested = togethers[0] if togethers else None
    counts = sum("copies" in r for r in pair.values())
    visible = [
        min(
            (p[2] for p, _, i, v in rows if i == identity and v["copies"] is not None),
            default=None,
        )
        for identity in pair
    ]
    if requested is None:
        status = "separate"
    else:
        q = lookup[requested]
        extracted = {
            identity
            for pos, _, identity, v in rows
            if pos[0] == requested and v["copies"] is not None
        }
        if len(extracted) == 2:
            status = "returned"
        elif q["unparsed"]:
            status = "check_parser"
        elif q["columns"]:
            status = "incomplete_response"
        elif q["filter_only"]:
            status = "filter_only"
        else:
            status = "omitted" if q["simple"] else "unknown_shape"
    return {
        "calls": sorted(limits),
        "joint": requested,
        "projection": status,
        "counts": counts,
        "counts_visible": max(visible) if counts == 2 else None,
        "add_column": requested if status == "omitted" else None,
    }


def observe(rows, lookup, metrics):
    pair = versions(rows)
    if pair is None:
        return None
    first = first_projection(rows, pair, lookup)
    state = {**first, "drop": None}
    if first["counts"] or any(
        lookup[pos[0]]["unparsed"] or lookup[pos[0]]["filter_only"] for pos, *_ in rows
    ):
        return state
    change = ordered_drop(pair)
    if not change:
        return state
    pos_rows = [r for r in sorted(metrics) if r[2] == change["new"] and r[3] and r[4]]
    first_metric = pos_rows[0] if pos_rows else None
    old_seen = bool(
        first_metric
        and any(
            p[2] == first_metric[0][2] and identity == change["old"]
            for p, _, identity, *_ in metrics
        )
    )
    state["drop"] = {**change, "metric": first_metric, "old_seen": old_seen}
    return state


def audit(data, meta):
    lookup = request_index(data, meta)
    history, choices = {}, {}
    times = sorted({pos[2] for pos, *_ in data["rs"] + data["readings"]})
    for t in times:
        visible = defaultdict(list)
        for r in data["rs"]:
            if r[0][2] <= t:
                visible[r[1]].append(r)
        eligible = {}
        unidentified = any(q["unparsed"] and q["pos"][2] <= t for q in lookup.values())
        for name, records in sorted(visible.items()):
            metrics = [m for m in data["readings"] if m[1] == name and m[0][2] <= t]
            state = observe(records, lookup, metrics)
            if state is None:
                continue
            slot = history.setdefault(name, {"at": t, "first": state, "complete": None})
            if state["counts"] == 2 and slot["complete"] is None:
                slot["complete"] = t
            if state["drop"] and not unidentified:
                eligible[name] = state["drop"]
        for mode in MODES:
            if mode in choices:
                continue
            selected = {
                n: d
                for n, d in eligible.items()
                if (mode.startswith("wide_") or d["order"] == "rev")
                and (mode.endswith("drop") or d["metric"] is not None)
                and (not mode.endswith("alone") or not d["old_seen"])
            }
            if not selected:
                continue
            choices[mode] = {
                "at": t,
                "candidates": selected,
                "selected": next(iter(selected)) if len(selected) == 1 else None,
            }
    return {"history": history, "choices": {k: choices.get(k) for k in MODES}}


def replay(meta):
    data = src.verified()
    require(meta.keys() == data.keys())
    rows = {key: audit(d, meta[key]) for key, d in data.items()}
    return {"source": src.DIGEST, "requests": meta, "cases": rows}


def recover():
    from scripts import replica_projection

    return replay(replica_projection.recover())


def verified():
    obj = h.get(DOC)
    require(h.digest(obj) == DIGEST and obj == replay(obj["requests"]))
    return obj
