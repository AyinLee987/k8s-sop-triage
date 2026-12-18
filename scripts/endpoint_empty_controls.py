"""Exercise empty and filtered page layouts with the fixed jq tool in isolation."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from scripts import service_pair_controls as control
from triage import endpoint_evidence, holmes_io, query_review

_NAME = "paymentservice"
_KIND = "endpointslices"
_PROJECTION = "{peers:[.endpoints[]?.addresses[]?]}"
_LABEL = '.metadata.labels["kubernetes.io/service-name"]'
_FILTERS = {
    "all": "",
    "implied": f'select({_LABEL}=="paymentservice")|',
    "excluded": f'select({_LABEL}=="shippingservice")|',
}


def _params(choice, wrapped):
    expr = ".items[]|" + _FILTERS[choice] + _PROJECTION
    return {**control._fixed(_NAME, _KIND), "jq_expr": "[" + expr + "]" if wrapped else expr}


def _record(stats, key, params, data, expected):
    original = deepcopy((params, data))
    summary = endpoint_evidence.summarize(params, data, address_states=True)
    assert original == (params, data)
    stats[key] += 1
    if summary is None:
        stats[key + "_held"] += 1
        return
    assert summary["slice_rows"] == summary["address_entries"] == expected
    assert summary["joint_ready"] == 0
    stats[key + "_visible"] += 1


def reproduce(source, jq):
    template = control.queries._templates(source)["jq"]
    left, right = control._fixtures(_NAME, "second_page")[_KIND]
    layouts = ([[]], [[], []], [left], [[], right], [left, []], [left, right])
    stats = Counter()
    with control.table._sandbox(jq, query_tools=True) as folder:
        for pages in layouts:
            total = sum(map(len, pages))
            active = sum(bool(page) for page in pages)
            for choice in _FILTERS:
                for wrapped in (False, True):
                    params = _params(choice, wrapped)
                    text, reads = control.paged._capture(
                        folder, template, params, control._path(_NAME, _KIND), pages
                    )
                    stats["tool_calls"] += 1
                    stats["api_reads"] += reads
                    data = holmes_io.parse_object(text)
                    visible = 0 if choice == "excluded" else total
                    n = active if wrapped else visible
                    assert data["total_items_processed"] == total
                    assert len(data["results"]) == data["matches_found"] == n
                    assert query_review._classify("jq", params, data) == ("nonempty" if n else "empty")
                    key = "api_empty" if not total else "present" if visible else "filtered"
                    _record(stats, key, params, data, visible)
                    if visible:
                        # Synthetic corruption only. Preserve outer counters
                        # and the API scope, but remove every projected row.
                        missing = [[] for _ in range(active)] if wrapped else []
                        broken = {**data, "results": missing, "matches_found": len(missing)}
                        _record(stats, "omitted", params, broken, 0)
    return dict(stats)
