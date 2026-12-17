"""Private preview for one known old-jq Deployment projection. Never evaluate or dispatch it."""

from __future__ import annotations

import re

from triage import dispatch_draft, dispatch_review, jq_fallback, query_review

# Match the entire request form used in the local version matrix. Keep name
# selection, annotation lookup, container order and both probe fields fixed.
_WORD = r"[A-Za-z_][A-Za-z_0-9]{0,62}"
_NAME = r'"([a-z0-9][a-z0-9.-]{0,62})"'
_MATCH = rf"\.metadata\.name\s*==\s*{_NAME}"
_SHAPE = re.compile(
    rf"\s*\.items\[\]\s*\|\s*select\s*\(\s*{_MATCH}\s+or\s+{_MATCH}\s+or\s+{_MATCH}\s*\)"
    rf"\s*\|\s*\{{\s*({_WORD})\s*:\s*\.metadata\.name\s*,\s*({_WORD})\s*:\s*"
    r'(?P<fallback>\.metadata\.annotations\["[A-Za-z0-9./_-]{1,253}"\]\s*//\s*"[A-Za-z0-9 /_.:!@()<>-]{0,128}")'
    rf"\s*,\s*({_WORD})\s*:\s*\[\s*\.spec\.template\.spec\.containers\[\]\s*\|\s*\{{"
    rf"\s*name\s*,\s*({_WORD})\s*:\s*\.({_WORD})\s*,\s*({_WORD})\s*:\s*\.({_WORD})"
    r"\s*\}\s*\]\s*\}\s*",
    flags=re.ASCII,
)


def _group(text):
    if not isinstance(text, str) or len(text) > 4094 or len(text.encode("utf8")) > 4094:
        return None
    match = _SHAPE.fullmatch(text)
    if not match:
        return None
    a, b, c, label, tag, _, parts, left, x, right, y = match.groups()
    if (
        len({a, b, c}) != 3
        or len({label, tag, parts}) != 3
        or len({"name", left, right}) != 3
        or {x, y} != {"livenessProbe", "readinessProbe"}
    ):
        return None
    start, end = match.span("fallback")
    expected = text[:start] + "(" + text[start:end] + ")" + text[end:]
    if jq_fallback.grouped(text) == expected and jq_fallback.grouped(expected) is None:
        return expected
    return None


def _unsigned(message, row, fn):
    # The dictionary API also accepts callers outside the SDK response gate.
    # Reject unknown fields before producing any copy, even for a single tool.
    fields = message.get("provider_specific_fields")
    index = row.get("index", 0)
    return (
        type(message) is type(row) is type(fn) is dict
        and message.keys() <= {"role", "content", "reasoning_content", "tool_calls", "provider_specific_fields"}
        and all(message.get(k) is None or type(message[k]) is str for k in ("content", "reasoning_content"))
        and (fields is None or (type(fields) is dict and fields == {"refusal": None}))
        and row.keys() <= {"type", "function", "id", "index"}
        and type(index) is int
        and index == 0
        and fn.keys() == {"name", "arguments"}
    )


def prepare(messages, *, jq_version):
    """Only the host may supply the known version. Never infer it from a diagnostic."""
    review = dispatch_review.plan(messages, static_checks=True)
    if review.state == "invalid":
        return dispatch_draft.Draft("invalid")
    findings = [n for n in review.items if n.summary["reason"] == "jq_fallback"]
    if not findings or (type(jq_version) is str and jq_version == "jq-1.8.1"):
        return dispatch_draft.Draft("unchanged")
    held = dispatch_draft.Draft("held")
    if type(jq_version) is not str or jq_version not in ("jq-1.6", "jq-1.7.1") or review.batch_size != 1:
        return held
    try:
        (row,) = messages[-1]["tool_calls"]
        fn = row["function"]
        params = query_review._object(fn["arguments"])
        if (
            not _unsigned(messages[-1], row, fn)
            or fn["name"] != dispatch_review._JQ
            or not query_review._valid_query("jq", params)
            or params["namespace"] != "boutique"
            or params["kind"] != "deployments"
            or any(params[k] not in (None, "") for k in ("field_selector", "label_selector"))
        ):
            return held
        grouped = _group(params["jq_expr"])
        if grouped is None:
            return held
        notice = dispatch_review.Notice(
            {"position": 1, "category": "deployment_fallback", "action": "preview"},
            {**params, "jq_expr": grouped},
        )
        return dispatch_draft._build(messages, review, [notice], True)
    except dispatch_review._INVALID:
        return held
