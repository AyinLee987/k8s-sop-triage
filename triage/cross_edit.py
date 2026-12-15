"""Local edits for explicit, refuted counts in a parsed diagnosis. No report writes."""

from __future__ import annotations

import re

from triage import boutique, checkout_cross

_SPACE = " \t　"

# A matching ratio need not describe this poll. Keep only independent facts
# we can recognize in full, including in other roots and report-level prose.
_LABEL = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,62}")
_OBSERVATION = re.compile(
    rf"(?:{checkout_cross._DELTA.pattern}|{checkout_cross._STEADY.pattern}|"
    rf"(?:下单|支付|购物车|首页)(?:延迟|耗时)(?:偏高|增加|升高|为?{checkout_cross._TIME}))。?"
)


def _independent(report, n, orders, slow, *, qualified=False, strict=None):
    for obj in (report, *report["root_causes"], *report.get("not_causes", [])):
        for key, value in obj.items():
            if obj is report and key in ("root_causes", "not_causes"):
                continue
            if value in (None, "", []):
                continue
            if qualified:
                if not isinstance(value, str) and key in ("object", "role", "mechanism", "confidence", "cause"):
                    return False
                if (
                    (key == "object" and boutique.event_object(value))
                    or (key == "role" and value in ("primary", "secondary"))
                    or (key == "confidence" and value in ("high", "medium", "low"))
                    or (key == "mechanism" and value in boutique.MECHANISMS)
                    or (key == "cause" and value == "unknown")
                ):
                    continue
            elif (
                key in ("object", "role", "mechanism", "confidence", "cause")
                and isinstance(value, str)
                and _LABEL.fullmatch(value)
            ):
                continue
            if key not in ("explanation", "explains", "cause", "evidence", "why", "unexplained"):
                return False
            for item in value if isinstance(value, list) else [value]:
                if not isinstance(item, str):
                    return False
                if _OBSERVATION.fullmatch(item.strip()) or checkout_cross._assertion(item, n, orders, slow):
                    continue
                if (
                    strict is not None
                    and (claim := checkout_cross._assertion(item, n, orders, strict))
                    and claim[1] == "gt"
                ):
                    continue
                return False
    return True


def _span(text, claim, n, orders, slow, qualifying):
    # Recheck the whole field before locating a clause. Its neighbours can
    # invalidate an otherwise affirmative claim (quotes, caveats, time scope).
    if checkout_cross._assertion(text, n, orders, slow) != claim:
        return None
    matches = []
    for part in re.finditer(r"[^；。]+", text):
        clause = part[0].strip(_SPACE)
        # A stated numerator for >180 must also agree with the literal count.
        # The monitor itself includes exactly 180; never silently change scope.
        if checkout_cross._assertion(clause, n, orders, qualifying) == claim:
            start = part.start() + len(part[0]) - len(part[0].lstrip(_SPACE))
            matches.append((start, start + len(clause)))
    return matches[0] if len(matches) == 1 else None


def _edit(field, text, item, n, orders, slow, exact, *, public=False, qualified=False, compact=False):
    kind, threshold = item.get("kind"), item.get("threshold")
    if threshold not in ("gt", "ge") or item.get("boundary_only") is not False:
        return None
    if threshold == "gt" and exact is None:
        return None
    qualifying = slow - exact if threshold == "gt" else slow
    span = _span(text, (kind, threshold), n, orders, qualifying if public or qualified else slow, qualifying)
    if not span:
        return None

    total, exceptions = item.get("denominator"), item.get("counterexamples")
    if type(total) is not int or type(exceptions) is not int or not 0 < exceptions <= total:
        return None
    if total != (qualifying if kind == "only_checkout" else orders):
        return None
    both = total - exceptions
    if not (0 <= both <= orders and 0 <= qualifying - both <= n - orders):
        return None

    op, complement = (">", "≤") if threshold == "gt" else ("≥", "<")
    if kind == "only_checkout":
        detail = f"耗时 {op}180 毫秒的 {total} 笔中，{both} 笔为下单尝试，{exceptions} 笔来自其他接口"
    else:
        detail = (
            f"{total} 笔下单尝试中，{both} 笔耗时 {op}180 毫秒，另有 {exceptions} 笔耗时 {complement}180 毫秒"
        )
    if public:
        source = "prompt.slow_orders" if compact else "prompt.routes"
        intro = f"本次监控共计 {n} 笔请求，" if compact else f"本次路由表共计 {n} 笔请求，"
    else:
        source = "sample.matrix"
        intro = f"事后核对本次监控采集的 {n} 笔请求，"
    return {
        "field": field,
        "start": span[0],
        "end": span[1],
        "replacement": intro + detail,
        "code": "checkout_counts",
        "basis": source,
    }


def propose(report, view, *, qualified=False) -> list[dict]:
    """Use a freshly recomputed checkout_cross view. Offsets index the decoded field."""
    if not isinstance(report, dict) or not isinstance(report.get("root_causes"), list):
        return []
    if not isinstance(view, dict) or type(view.get("version")) is not int or view["version"] != 1:
        return []
    counts = [view.get(key) for key in ("requests", "orders", "slow_180ms", "exactly_180ms")]
    if any(type(v) is not int for v in counts):
        return []
    n, orders, slow, exact = counts
    if not (0 < n < 2**63 and 0 <= orders <= n and 0 <= exact <= slow <= n):
        return []
    if not _independent(report, n, orders, slow, qualified=qualified, strict=slow - exact if qualified else None):
        return []

    # Field names are built from the parsed report, never interpreted as paths
    # supplied by the view. The current recognizer permits one claim per field.
    findings = view.get("findings")
    if not isinstance(findings, list):
        return []
    by_field = {}
    for item in findings:
        if not isinstance(item, dict) or not isinstance(item.get("field"), str):
            return []
        field = item["field"]
        if field in by_field:
            return []
        by_field[field] = item

    edits = []
    for field, text in checkout_cross._statements(report):
        if field not in by_field or (field != "explanation" and not field.endswith(".explains")):
            continue
        if edit := _edit(field, text, by_field[field], *counts, qualified=qualified):
            edits.append(edit)
    return edits
