"""Suggest one read-only EndpointSlice projection after two complementary failures.

The proposal is not a tool call. Only a host that has the original uncompressed
history may examine the local parameters. It must never dispatch from a summary.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import (
    decision_columns,
    decision_drift,
    dispatch_review,
    drift_prompt,
    endpoint_query,
    query_review,
    revision_projection,
    tool_coach,
    tool_retry_context,
    turn_replay,
)
from triage.dispatch_review import _require

_LABEL = ".metadata.labels.kubernetes.io/service-name"
_EXPR = (
    '.items[] | {name: .metadata.name, service: .metadata.labels["kubernetes.io/service-name"], '
    "addresses: [.endpoints[]?.addresses[]?]}"
)


@dataclass(frozen=True)
class Proposal:
    state: str
    turn: int | None = None
    address_issued: int | None = None
    label_issued: int | None = None
    params: dict | None = field(default=None, repr=False)

    def summary(self):
        if self.params is None:
            return {"state": self.state}
        return {
            "state": self.state,
            "turn": self.turn,
            "address_issued": self.address_issued,
            "label_issued": self.label_issued,
            "tool": "kubernetes_jq_query",
            "fields": ["slice_name", "service_label", "all_addresses"],
        }


def _read(req, reply, kind):
    fn = req["function"]
    _require(query_review.TOOLS.get(fn["name"]) == kind and tool_retry_context._plain(req, reply))
    sent = query_review._object(fn["arguments"])
    _require(query_review._valid_query(kind, sent))
    state, body = turn_replay.visible_body(sent, reply, fn["name"])
    _require(state == "verified")
    data = query_review._object(body)
    expected = "jq_index" if kind == "jq" else "nonempty"
    _require(query_review._classify(kind, sent, data) == expected)
    return sent, data


def _labels(sent, data):
    columns = sent["columns"]
    if decision_columns._projection(columns, kind="endpointslices") != []:
        return False
    parts = [part.partition(":")[2] for part in columns.split(",")]
    if sorted(parts) != sorted([".metadata.name", _LABEL]):
        return False
    names = set()
    for row in data["rows"]:
        cells = row.split()
        if len(cells) != 2 or cells[parts.index(_LABEL)] != "<none>":
            return False
        name = cells[parts.index(".metadata.name")]
        if name in names or len(name) > 253 or not all(decision_drift._namespace(s) for s in name.split(".")):
            return False
        names.add(name)
    return bool(names)


def _addresses(sent, data):
    # The generic parser also recognizes filtered objects. Do not drop
    # predicates, wrapping, extra fields, or an alternative output meaning.
    expr = sent["jq_expr"]
    if not endpoint_query._compact(expr).startswith(".items[]|{"):
        return False
    shape = endpoint_query._projection(expr)
    return (
        data["scope"]["api_version"] == "discovery.k8s.io/v1"
        and shape.address_index == "direct"
        and set(shape.fields) == {"name", "addresses"}
        and shape.fields["name"] == ".metadata.name"
        and bool(endpoint_query._IP.fullmatch(shape.fields["addresses"]))
    )


def _preview(history, compacted):
    _require(compacted is False)
    turn, _ = drift_prompt._checked_history(history)
    last = max(i for i, m in enumerate(history) if m["role"] == "assistant")
    decision_drift._prefix(history[: last + 1], compacted)
    batch = tool_coach._arrivals(history)
    if len(batch) != 2:
        return Proposal("review_batch")
    by_kind = {
        query_review.TOOLS.get(req["function"]["name"]): (pos, req, reply) for pos, req, reply in batch
    }
    if set(by_kind) != {"jq", "table"}:
        return Proposal("review_batch")
    a, read, reply = by_kind["jq"]
    b, table, display = by_kind["table"]
    jq, data = _read(read, reply, "jq")
    columns, rows = _read(table, display, "table")
    if columns["filter_pattern"]:
        return Proposal("review_row_filter")
    namespace = jq["namespace"]
    if not decision_drift._namespace(namespace) or any(
        p["kind"] != "endpointslices"
        or p["namespace"] != namespace
        or p["field_selector"]
        or p["label_selector"]
        for p in (jq, columns)
    ):
        return Proposal("review_scope")
    if not _labels(columns, rows) or not _addresses(jq, data):
        return Proposal("review_projection")
    # Require both local findings in the same completed batch. The first
    # warning alone cannot establish that the address query failed.
    found = decision_drift._completed_actions(history, turn)
    if {(e["issued"], e["kind"], e["verified_by"]) for e in found} != {
        (a["issued"], "address_index", "reply"),
        (b["issued"], "metadata_path", "draft"),
    }:
        return Proposal("review_evidence")
    params = {
        "kind": "endpointslices",
        "namespace": namespace,
        "field_selector": None,
        "label_selector": None,
        "jq_expr": _EXPR,
    }
    if revision_projection._duplicate(history, params):
        return Proposal("review_previous")
    return Proposal("confirm_pair", turn, a["issued"], b["issued"], params)


def preview(history, *, compacted):
    """After both replies arrive, offer a fresh read for human review, never a rewrite."""
    try:
        return _preview(history, compacted)
    except dispatch_review._INVALID:
        return Proposal("unverified")
