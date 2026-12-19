"""Project later evidence for the first verified actions in an already bounded history."""

from __future__ import annotations

from scripts import (
    drift_prefix_containers,
    drift_prefix_logs,
    drift_prefix_metadata,
    drift_prefix_selectors,
)
from triage.redecision import require

# Use one list for extraction, per-prefix checks, projection and display.
# Each reader rechecks its own source and page within the given prefix.
_READERS = {
    "metadata_pages": ("metadata_checks", drift_prefix_metadata),
    "log_pages": ("time_checks", drift_prefix_logs),
    "container_pages": ("container_checks", drift_prefix_containers),
    "selector_pages": ("selector_checks", drift_prefix_selectors),
}


def trace_pages(messages, record):
    for key, (source, reader) in _READERS.items():
        yield key, reader.trace(messages, record.get(source, ()))


def page_notes(row):
    for key, (_, reader) in _READERS.items():
        for page in row.get(key, ()):
            yield reader.describe(page)


def has_followup(source):
    """Count the original action once, even if several pages or checks point back to it."""
    return bool(
        source.get("changes")
        or source.get("single_page")
        or source.get("filter_check", {}).get("later")
        or any(source.get(key) for key in _READERS)
    )


def followup_usage(sources):
    """Deduplicate only within one investigation, across both evidence and request changes."""
    by_call = {}
    receipts = set()
    for source in sources:
        requests = {r["issued"] for r in source.get("changes", ())}
        pages = set(source.get("single_page", {}).get("issued", ()))
        for key in _READERS:
            pages.update(p["issued"] for p in source.get(key, ()))
        for q in source.get("filter_check", {}).get("later", ()):
            requests.add(q["issued"])
            if "page" in q:
                pages.add(q["issued"])
        receipts.update(pages)
        for number in requests | pages:
            by_call.setdefault(number, set()).add(source["issued"])
    shared = {n: sorted(ids) for n, ids in sorted(by_call.items()) if len(ids) > 1}
    return len(by_call), len(receipts), shared


def _position(record, row):
    if "archive_by_issued" not in record:
        return row
    n = row["issued"]
    slots = record["archive_by_issued"]
    require(1 <= n <= len(slots))
    return {**row, "archive": slots[n - 1]}


def project(record, first):
    """Join by original action within this investigation. Never read messages or the archive."""
    sources = {
        (a["turn"], a["issued"]): _position(record, {k: a[k] for k in ("turn", "issued")})
        for a in first
        if a["issued"] is not None
    }
    if not sources:
        return []
    by_id = {item["issued"]: item for item in sources.values()}
    for error in record["errors"]:
        target = sources.get((error["turn"], error["issued"]))
        proof = error.get("followup")
        if target is None or not proof:
            continue
        require(error["turn"] < error["visible_from"] < proof["visible_from"] <= record["turns"])
        target["single_page"] = {**proof, "pages": [_position(record, p) for p in proof["pages"]]}

    losses = {
        (r["prior_issued"], r["turn"], r["issued"]): r
        for key in ("column_losses", "endpoint_changes")
        for r in record.get(key, ())
    }
    for gap in record["gaps"]:
        # An ambiguous prior does not establish which of several requests changed.
        if len(gap["prior"]) != 1 or gap["prior"][0] not in by_id:
            continue
        n = gap["prior"][0]
        target = by_id[n]
        require(target["turn"] < gap["turn"] <= record["turns"])
        change = _position(record, gap)
        if loss := losses.get((n, gap["turn"], gap["issued"])):
            change = {**change, "loss": loss}
        target.setdefault("changes", []).append(change)

    for change in record.get("column_changes", ()):
        target = sources.get((change["prior_turn"], change["prior_issued"]))
        if target is not None:
            require(target["turn"] < change["turn"] <= record["turns"])
            target.setdefault("changes", []).append(_position(record, change))
    for target in sources.values():
        if "changes" in target:
            target["changes"].sort(key=lambda r: (r["turn"], r["issued"]))

    # First same-resource attempts can point to a different task. Keep them out
    # of has_followup and followup_usage, which count only the established links.
    for query in record.get("metadata_queries", ()):
        target = sources.get((query["prior_turn"], query["prior_issued"]))
        if target is not None:
            require(target["turn"] < query["prior_visible_from"] <= query["turn"] <= record["turns"])
            if "visible_from" in query:
                require(query["turn"] < query["visible_from"] <= record["turns"])
            target.setdefault("metadata_queries", []).append(_position(record, query))

    for key in _READERS:
        for page in record.get(key, ()):
            target = sources.get((page["prior_turn"], page["prior_issued"]))
            if target is None:
                continue
            require(
                target["turn"]
                < page["prior_visible_from"]
                <= page["turn"]
                < page["visible_from"]
                <= record["turns"]
            )
            target.setdefault(key, []).append(_position(record, page))

    for check in record.get("filter_checks", ()):
        target = sources.get((check["turn"], check["issued"]))
        if target is None:
            continue
        numbers = set(check["first_query"] + check["first_rows"] + check["first_match"])
        later = [_position(record, q) for q in check["later"] if q["issued"] in numbers]
        require(check["turn"] < check["visible_from"] <= record["turns"])
        for q in later:
            require(check["visible_from"] <= q["turn"] <= record["turns"])
            if "page" in q:
                require(q["turn"] < q["page"]["visible_from"] <= record["turns"])
        target["filter_check"] = {**check, "later": later}
    return list(sources.values())
