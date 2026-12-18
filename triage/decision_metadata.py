"""A Kubernetes metadata map has scalar values. A second field cannot recover a dotted key."""

from __future__ import annotations

import re

from triage import decision_columns

# Restrict to simple, unescaped, qualified names on known API resources.
# Slashes, missing values and field aliases in isolation are not evidence.
_PATH = re.compile(
    r"\.metadata\.(labels|annotations)\."
    r"[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+/[A-Za-z0-9][A-Za-z0-9_-]*"
)
_KINDS = {"replicasets", "deployments", "endpointslices", "services", "pods", "nodes"}


def checks(turn, drafts):
    for issued, req in drafts:
        sent = decision_columns.table_args(req)
        if not sent or sent["kind"] not in _KINDS:
            continue
        fields = sent["columns"]
        if decision_columns._projection(fields) is None:
            continue
        problems = []
        for i, part in enumerate(fields.split(","), 1):
            if match := _PATH.fullmatch(part.partition(":")[2]):
                problems.append({"column": i, "map": match[1]})
        if problems:
            yield {
                "kind": "metadata_path",
                "turn": turn,
                "issued": issued,
                "prior": [],
                "metadata": problems,
            }
