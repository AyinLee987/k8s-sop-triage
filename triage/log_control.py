"""Eligibility of a linked log reply as the successful side of a retrospective comparison."""

from __future__ import annotations

from triage import log_stages, tool_evidence
from triage.log_preview import FOOTER, split_output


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
