"""A separate, unexecuted ReplicaSet projection. Keep all user arguments private."""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import decision_columns, decision_drift, query_review

_NAME = ".metadata.name"
_REV = ".metadata.annotations.deployment.kubernetes.io/revision"
ESCAPED_REV = r".metadata.annotations.deployment\.kubernetes\.io/revision"
_FIRST = ".spec.template.spec.containers[0].image"
_ALL = ".spec.template.spec.containers[*].image"
_FIELDS = {
    _NAME: ".metadata.name",
    _REV: '.metadata.annotations["deployment.kubernetes.io/revision"]',
    ".metadata.creationTimestamp": ".metadata.creationTimestamp",
    ".spec.replicas": ".spec.replicas",
    ".status.readyReplicas": ".status.readyReplicas",
    _FIRST: ".spec.template.spec.containers[0].image",
    _ALL: "[.spec.template.spec.containers[]? | .image]",
}
_TOOL = "kubernetes_jq_query"


@dataclass(frozen=True)
class Proposal:
    state: str
    column: int | None = None
    width: int = 0
    params: dict | None = field(default=None, repr=False)
    same_as_issued: int | None = None

    def summary(self):
        if self.same_as_issued is not None:
            return {"state": self.state, "same_as_issued": self.same_as_issued}
        if self.params is None:
            return {"state": self.state}
        return {"state": self.state, "tool": _TOOL, "revision_column": self.column, "columns": self.width}


def _duplicate(history, target):
    """Reject an identical query including null/omitted/empty optional selectors."""
    for msg in history:
        for call in msg.get("tool_calls") or ():
            fn = call["function"]
            if fn["name"] != _TOOL:
                continue
            sent = query_review._object(fn["arguments"])
            if not sent:
                continue
            if any(sent.get(k) not in ("", None) for k in ("label_selector", "field_selector")):
                continue
            if all(sent.get(k) == target[k] for k in ("kind", "namespace", "jq_expr")):
                return True
    return False


def _plan(history, row, request):
    """Caller supplies the matching action recomputed on an unsigned draft."""
    sent = decision_columns.table_args(request)
    if not sent or row["kind"] != "metadata_path":
        return Proposal("review_projection")
    if sent.get("filter_pattern"):
        return Proposal("review_row_filter")
    if (
        sent["kind"] != "replicasets"
        or not decision_drift._namespace(sent.get("namespace"))
        or sent.get("label_selector")
        or sent.get("field_selector")
    ):
        return Proposal("review_scope")
    paths = [col.partition(":")[2] for col in sent["columns"].split(",")]
    if (
        not {_NAME, _REV} <= set(paths) <= _FIELDS.keys()
        or len(paths) != len(set(paths))
        or {_FIRST, _ALL} <= set(paths)
        or row.get("metadata") != [{"column": paths.index(_REV) + 1, "map": "annotations"}]
    ):
        return Proposal("review_projection")
    # Only fixed expressions, never aliases, keys or values interpolated from the draft.
    fields = [f"c{i}: {_FIELDS[path]}" for i, path in enumerate(paths, 1)]
    params = {k: v for k, v in sent.items() if k not in ("columns", "filter_pattern")}
    params["jq_expr"] = ".items[] | {" + ", ".join(fields) + "}"
    complete = {"label_selector": None, "field_selector": None, **params}
    if not query_review._valid_query("jq", complete) or _duplicate(history, complete):
        return Proposal("review_projection")
    return Proposal("confirm_revision_query", paths.index(_REV) + 1, len(paths), params)


def _parallel(history, step, issued):
    """One proposed lookup per exact projection in this unsigned batch, in issue order."""
    rows = {
        row["issued"]: row
        for row in decision_drift.verified_actions(step)
        if row["turn"] == step["turn"] and row["kind"] == "metadata_path"
    }
    first = {}
    proposals = {}
    for call in history[-1]["tool_calls"]:
        number = issued[call["id"]]
        if number not in rows:
            continue
        prop = _plan(history, rows[number], call)
        if prop.params is not None:
            # Empty or omitted selectors are equivalent for these unfiltered projections.
            key = tuple(sorted((k, v) for k, v in prop.params.items() if v not in (None, "")))
            if key in first:
                prop = Proposal("shared_revision_query", same_as_issued=first[key])
            else:
                first[key] = number
        proposals[number] = prop
    return proposals
