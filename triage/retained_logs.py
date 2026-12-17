"""Private, authenticated single-container log bodies in their order of visibility."""

from __future__ import annotations

from triage import grading_feedback, log_handoff, log_preview, log_second_page


def _require(ok):
    if not ok:
        raise ValueError("invalid retained log experiment")


def pages(raw, counts):
    """Yield original handoff metadata and body, including pages too short for a second view.

    The call number refers to the archive. The row position follows visibility
    and may differ even before unverified and unsupported pages are skipped.
    """
    _require(isinstance(raw, dict) and not grading_feedback.FIELDS.intersection(raw))
    report = log_handoff.inspect(raw)
    _require(report is not None)
    for row in report["rows"]:
        counts["calls"] += 1
        if row["state"] not in ("displayed", "omitted"):
            continue
        counts["nonempty"] += 1
        if row["multiple_containers"]:
            counts["multi"] += 1
            continue
        call = row["call"]
        _require(type(call) is int and 1 <= call <= len(raw["tool_calls"]))
        saved = raw["tool_calls"][call - 1]["result"]["data"]
        body, footer = log_preview.split_output(saved.replace("\r\n", "\n").lstrip("\n"))
        lines = body.splitlines()
        if not footer or log_preview.clipped(body) or len(lines) != row["shown"]:
            counts["unaligned"] += 1
            continue
        if (
            len(body.encode("utf8")) > log_second_page.MAX_BYTES
            or len(lines) > log_second_page.MAX_LINES
            or not all(s.strip() for s in lines)
        ):
            counts["unsupported"] += 1
            continue
        counts["retained"] += 1
        yield row, body
