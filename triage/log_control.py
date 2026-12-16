"""Bind log sources for retrospective comparisons and service-wide exclusion review."""

from __future__ import annotations

import re

from triage import log_stages, tool_evidence
from triage.boutique import SERVICES
from triage.holmes_io import evidence_history
from triage.log_preview import FOOTER, clipped, split_output

LOG_FIELDS = log_stages._FIELDS | {"container", "container_name", "previous", "previous_logs", "all_containers"}
_LABEL = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_DECLARATION = re.compile(r"^\s*[-*]?\s*(?:pods?|namespaces?)\s*:", re.IGNORECASE)


def _source_labels(body, namespace, pod):
    """Only compare explicit labels. A service mentioned in a filter or a log line is not a target."""
    lines, footer = split_output(body)
    if "LOG QUERY METADATA" in lines or any(_DECLARATION.match(line) for line in lines.splitlines()):
        return False
    if not footer:
        return True
    labels = [line for line in footer.splitlines() if _DECLARATION.match(line)]
    return labels == [f"- Pod: {pod}", f"- Namespace: {namespace}"]


def _identified(namespace, pod, service):
    if not isinstance(namespace, str) or len(namespace) > 63 or not _LABEL.fullmatch(namespace):
        return False
    if not isinstance(pod, str) or len(pod) > 253 or not _LABEL.fullmatch(pod):
        return False
    if namespace != "boutique":
        return True
    # A prefix match alone would silently place cartservice-shippingservice-x
    # outside shippingservice's evidence, even though the label is ambiguous.
    if not service or (pod != service and not pod.startswith(service + "-")):
        return False
    return not any(f"-{name}-" in f"-{pod}-" for name in SERVICES if name != service)


def sources_known(record, events, log_args):
    """Veto service-wide edits if a linked log call cannot be placed inside or outside the service."""
    # Run only on a fully linked history. The archive can veto, never supply a missing source.
    replies = {m["tool_call_id"]: m for m in evidence_history(record) if isinstance(m, dict) and m.get("role") == "tool"}
    for event in events:
        if event["tool"] != "fetch_pod_logs":
            continue
        index = event["call"]
        params = log_args.get(index, {})
        namespace, pod = params.get("namespace"), params.get("pod_name")
        if params.keys() - LOG_FIELDS or not _identified(namespace, pod, event["service"]):
            return False
        call = record["tool_calls"][index - 1]
        result = call["result"]
        if "params" in result and not tool_evidence.parameters_match(
            "fetch_pod_logs", params, result["params"]
        ):
            return False
        cid = call["tool_call_id"]
        issue, body = tool_evidence.unpack(replies[cid]["content"], params, cid, "fetch_pod_logs")
        if issue or not _source_labels(body, namespace, pod):
            return False
        saved = result.get("data")
        if (
            "data" in result
            and not (saved is None and event["status"] == "error")
            and (not isinstance(saved, str) or saved.replace("\r\n", "\n").strip() != body.strip())
        ):
            return False
    return True


def conflicting_error(call, params, message):
    """A recorded error can be a failed attempt, never a source of log lines."""
    result = call["result"]
    if any(part.get("status", "error") != "error" for part in (call, message)):
        return True
    if "params" in result and not tool_evidence.parameters_match("fetch_pod_logs", params, result["params"]):
        return True
    issue, _ = tool_evidence.unpack(message["content"], params, call["tool_call_id"], "fetch_pod_logs")
    return bool(issue)


def usable(params, text):
    """Return whether actual log lines can serve as a control. Do not grant coverage here."""
    from triage import log_funnel, log_retry

    body, footer = split_output(text.replace("\r\n", "\n"))
    bare = body.strip()
    if (
        not bare
        or clipped(bare)
        or bare in ("No logs", "No logs found", "No logs found.")
        or bare.startswith((log_retry.REPEAT_TEXT, "Total logs found before filtering:"))
        or "LOG QUERY METADATA" in bare
    ):
        return False
    if not footer:
        # A plain legacy line is useful. Explicit wrappers have already been
        # checked separately against the request, status and saved payload.
        return True
    if len(footer) > 65536 or not FOOTER.search(footer) or footer.count("LOG QUERY METADATA") != 1:
        return False
    if "Time Context:" in footer:
        # Reuse the formatter with the exact query (including mixed relative
        # and absolute clocks). These receipts are not input to the planner.
        if params.keys() - log_stages._FIELDS or params.get("namespace") != "boutique":
            return False
        selection = {k: params.get(k) for k in log_stages._FIELDS}
        if not isinstance(selection["pod_name"], str):
            return False
        return log_funnel._formatted_totals(selection, text) is not None
    # Older pages without a clock must still have matching line counts.
    # Accept only the short layouts, without conflicting source declarations.
    from triage.log_pages import _counts

    rows = [line for line in footer.splitlines() if line]
    bar = "=" * 80
    if (
        len(rows) not in (6, 8)
        or rows[-1] != bar
        or not rows[-3].startswith("Total logs found before filtering: ")
        or not rows[-2].startswith("Display: ")
    ):
        return False
    if len(rows) == 8 and rows[3:5] != [
        f"- Pod: {params.get('pod_name')}",
        f"- Namespace: {params.get('namespace')}",
    ]:
        return False
    return bool(_counts(params, body, footer))
