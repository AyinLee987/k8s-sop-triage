"""Identify which side of a Service/EndpointSlice comparison lacks evidence.

A reference tuple describes the checked-in deployment. A later Service
observation is a separate checkpoint. Neither replaces the original verdict.
"""

from __future__ import annotations

from collections import Counter

from triage import (
    endpoint_evidence,
    endpoint_overlap,
    service_projection,
    service_targets,
)

_FIELDS = {"name", "protocol", "port"}


def missing_fields(shape):
    """Fields omitted by this slice projection, irrespective of returned values."""
    if not shape.slice_key:
        return sorted(_FIELDS)
    if shape.slice_access == "plain":
        return []
    sources = {s.removeprefix(".") for s in (shape.slice_fields or {}).values()}
    if shape.slice_number == ".":
        sources.add("port")
    return sorted(_FIELDS - sources)


def _need(mapping, reference):
    if mapping not in ("no_service", "incomplete", "verified"):
        return "review_mapping"
    if not reference["ready_addressed"]:
        return "review_members"
    # A comparison describes this page's explicitly ready, addressed members.
    # Never let a single known tuple erase unresolved members on another slice.
    if reference["target_ready"] and reference["target_other"]:
        return "conflict"
    if reference["target_unresolved"] and (reference["target_ready"] or reference["target_other"]):
        return "review_partial"
    if reference["target_other"]:
        return "review_difference"
    if mapping == "verified":
        return "matched" if reference["target_ready"] else "slice"
    return "service" if reference["target_ready"] else "both"


def _checkpoint(item, reference):
    if item["counts"] is not None and any(item["counts"][k] != v for k, v in reference.items()):
        raise ValueError("inconsistent service reference")
    return {
        "mapping": item["mapping"],
        "selector": item["selector"],
        "service_calls": item["service_calls"],
        "need": _need(item["mapping"], reference),
        "observed_matches": item["counts"]["target_ready"] if item["counts"] is not None else None,
    }


def _compare(item, reference, services, cutoff):
    """Compare observations with and without the supplement at exactly the same turn."""
    current = _checkpoint(item, reference)
    reasons = {event["call"]: event["supplemental"] for event, _ in services if "supplemental" in event}
    extra = [
        {"call": call, "fields": list(reasons[call])} for call in current["service_calls"] if call in reasons
    ]
    if not extra:
        return current
    original = [(event, rows) for event, rows in services if "supplemental" not in event]
    selector, mapping, _ = service_targets._mapping(item["service"], original, cutoff)
    current["supplemental"] = extra
    current["original"] = {"selector": selector, "mapping": mapping, "need": _need(mapping, reference)}
    return current


def _item(item, shape, rows, services, visible):
    name = item["service"]
    title, _, target = service_projection._PORTS[name]
    counts = endpoint_evidence._count(shape, rows, (title, "TCP", target))
    reference = {
        key: counts[key] for key in ("ready_addressed", "target_ready", "target_other", "target_unresolved")
    }
    first = _compare(item, reference, services, visible)
    # One observation cutoff per assistant turn. Simultaneous results must
    # not create a spurious intermediate state or override a prior conflict.
    cutoffs = sorted(
        {e["visible_from"] for e, items in services if e["visible_from"] > visible and name in items}
    )
    later = []
    for cutoff in cutoffs:
        after = service_targets._item(name, shape, rows, services, cutoff)
        later.append({"visible_from": cutoff, **_compare(after, reference, services, cutoff)})
    return {"service": name, "reference": reference, "first": first, "later": later}


def _page(row, pair, services):
    visible = row["visible_from"]
    view = service_targets.assess(*pair, services, visible) if pair else {"state": "unverified", "items": []}
    page = {k: row[k] for k in ("turn", "call", "visible_from")}
    page.update(state=view["state"], items=[])
    if not view["items"]:
        return page
    params, data = pair
    shape, filtered, service, _, _ = endpoint_overlap._member_plan(params["jq_expr"])
    rows = endpoint_overlap._member_rows(params, data, shape, filtered, service)
    page["nested_ports"] = bool(shape.port_key)
    page["slice_ports"] = bool(shape.slice_key)
    if shape.port_service is not None:
        page["port_service"] = shape.port_service
    page["missing_fields"] = missing_fields(shape)
    for item in view["items"]:
        group = [r for r in rows if r[service] == item["service"]]
        page["items"].append(_item(item, shape, group, services, visible))
    return page


def inspect(raw, *, review_fields=False):
    try:
        services, slices, turns = service_targets._linked(raw, review_fields=review_fields)
        pages = [_page(row, pair, services) for row, pair in slices]
        pages.sort(key=lambda p: (p["visible_from"], p["call"]))
        return {"state": "ready", "turns": turns, "pages": pages}
    except service_targets._INVALID:
        return {"state": "abstain", "pages": []}


def _count(values):
    return dict(sorted(Counter(values).items()))


def impact(runs):
    """Count each page/service group once, even if later observations change it repeatedly."""
    changes = []
    for run in runs.values():
        for page in run["pages"]:
            for group in page["items"]:
                observed = [s for s in [group["first"], *group["later"]] if "original" in s]
                if observed:
                    changes.append(
                        {
                            key
                            for step in observed
                            for key in step["original"]
                            if step[key] != step["original"][key]
                        }
                    )
    return {
        "groups": len(changes),
        **{key: sum(key in diff for diff in changes) for key in ("selector", "mapping", "need")},
    }


def _layout(page, item):
    if not page["slice_ports"] or page.get("port_service", item["service"]) != item["service"]:
        return "nested_only" if page["nested_ports"] else "absent"
    return "partial" if page["missing_fields"] else "requested"


def cohort(runs):
    pages = [p for r in runs.values() for p in r["pages"]]
    groups = [(p, g) for p in pages for g in p["items"]]
    items = [g for _, g in groups]
    final = [g["later"][-1] if g["later"] else g["first"] for g in items]
    return {
        "runs": len(runs),
        "states": _count(r["state"] for r in runs.values()),
        "pages": _count(p["state"] for p in pages),
        "groups": len(items),
        "mapping": _count(g["first"]["mapping"] for g in items),
        "initial": _count(g["first"]["need"] for g in items),
        "final": _count(x["need"] for x in final),
        "later_groups": sum(bool(g["later"]) for g in items),
        "changed_groups": sum(any(step["need"] != g["first"]["need"] for step in g["later"]) for g in items),
        "slice_projection": _count(_layout(page, item) for page, item in groups),
    }
