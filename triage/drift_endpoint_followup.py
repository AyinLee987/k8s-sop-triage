"""Read new single-page evidence for the earliest confirmed EndpointSlice errors.

Only for complete, uncompressed history. One page may cover several earlier
errors. Never pool fields across pages or imply present workload health.
"""

from __future__ import annotations

from triage import decision_recovery, drift_prompt, endpoint_progress
from triage.redecision import require

_KINDS = {"address_index", "nested_port_iteration"}


def _sources(first, turn):
    return {
        (v["turn"], v["issued"]): v
        for v in first
        if v["kind"] in _KINDS and v["verified_by"] == "reply" and v["verified_from"] <= turn
    }


def _best(origin, pages, turn):
    """Use the existing single-page rank, never a group-wide coverage claim."""
    n = origin["issued"]
    best = {}
    for page in pages:
        # Previously visible or simultaneous full evidence is not a response
        # to this error. Do not issue a new gap notice when it already exists.
        if page["turn"] < origin["visible_from"] and not page["missing"]:
            return []
        decision_recovery._keep(best, origin, page, page["fields"], page["missing"], {})
    if n not in best or best[n]["visible_from"] != turn + 1:
        return []
    # Equal-rank complementary pages are independent observations, even
    # when the historical report selected only one of their field sets.
    return [
        p
        for p in pages
        if p["turn"] == turn
        and p["visible_from"] == turn + 1
        and len(p["missing"]) == len(best[n]["missing"])
    ]


def _latest(history, first):
    turn, issued = drift_prompt._checked_history(history)
    sources = _sources(first, turn)
    seen = {}
    if sources:
        for group in endpoint_progress.at_decision(history):
            if not group["new_pages"]:
                continue
            for error in group["errors"]:
                hit = sources.get((error["turn"], error["issued"]))
                if not hit:
                    continue
                require(error["visible_from"] == hit["verified_from"])
                for page in _best(error, group["pages"], turn):
                    n = page["issued"]
                    require(n in group["new_pages"] and n > hit["issued"])
                    key = (n, tuple(page["fields"]), tuple(page["missing"]), page["ready_label"])
                    seen.setdefault(key, []).append(
                        {"turn": hit["turn"], "issued": hit["issued"], "kind": hit["kind"]}
                    )
    rows = []
    for (number, fields, missing, ready), origins in sorted(seen.items()):
        rows.append(
            {
                "issued": number,
                "fields": list(fields),
                "missing": list(missing),
                "ready_label": ready,
                "origins": sorted(origins, key=lambda row: row["issued"]),
            }
        )
    return {"through_turn": turn, "pages": rows}, issued
