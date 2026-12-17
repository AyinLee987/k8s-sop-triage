"""Count later hints for the same tool error, independently of exact request repetition."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict

from triage import (
    coach_feedback,
    coach_followup,
    holmes_io,
    log_arguments,
    query_arguments,
    query_review,
)


def _classify(fn, code):
    """Local scope is never copied into the report. Compare literal targets, not live objects."""
    name = fn["name"]
    text = fn["arguments"]
    if name == "fetch_pod_logs":
        problem = log_arguments.diagnose(text)
        params = problem.params
        return "log", problem.key, (params["namespace"], params["pod_name"]), text

    kind = query_review.TOOLS[name]
    original = query_review._object(text)
    if code == "query_unquoted":
        problem = query_arguments.diagnose(kind, text)
        field, params = problem.field, problem.params
    elif code == "selector":
        # The tool's diagnostic need not distinguish a field selector from a label selector.
        # Require an exact repeat for this unlocalized error.
        return kind, None, None, original
    else:
        field, params = query_review._FIELD[kind], original
    # Verified compact jq responses have an explicit null for each
    # omitted selector in their scope. Keep original keys for exactness.
    target = (params["namespace"], params["kind"], params.get("field_selector"), params.get("label_selector"))
    return kind, field, target, original if original is not None else text


def _rows(raw, check):
    if not check["hints"]:
        return []
    repeated = {link["call"] for row in check["rows"] for link in row["later"] if link["same_error"]}
    return compare(raw, check["rows"], repeated)


def compare(raw, rows, repeated):
    """Compare already verified positions. Do not require experimental exposure for a family match."""
    if not rows:
        return []
    functions = {
        req["id"]: req["function"]
        for msg in holmes_io.history(raw)
        if msg["role"] == "assistant"
        for req in msg.get("tool_calls") or ()
    }
    families = defaultdict(list)
    result = []
    # Reply order is independent of issue order. The latest eligible observation can never
    # be the current request or a parallel sibling, since visible_from must exceed turn.
    # Ordinary audits retain issue order. Preserve the archived tie-break for older trial reports.
    for row in sorted(rows, key=lambda r: (r["visible_from"], r["turn"], r.get("issued", r["call"]))):
        call, turn, visible, code = (row[key] for key in ("call", "turn", "visible_from", "code"))
        fn = functions[raw["tool_calls"][call - 1]["tool_call_id"]]
        tool, field, target, args = _classify(fn, code)
        chain = families[fn["name"], code, field]
        if not 1 <= turn < visible:
            raise ValueError("invalid visibility")
        record = {
            "call": call,
            "turn": turn,
            "visible_from": visible,
            "tool": tool,
            "code": code,
            "field": field,
            "source": None,
            "depth": 1,
            "exact": False,
            "target": None,
            "any_exact": call in repeated,
        }
        stop = bisect_right(chain, turn, key=lambda x: x[0]["visible_from"])
        for i in range(stop - 1, -1, -1):
            prior, scope, original = chain[i]
            exact = holmes_io._same_json(args, original)
            if field is None and not exact:
                continue
            relation = "unknown" if target is None else "same" if target == scope else "changed"
            record.update(source=prior["call"], depth=prior["depth"] + 1, exact=exact, target=relation)
            break
        if record["exact"] and not record["any_exact"]:
            raise ValueError("inconsistent exact match")
        chain.append((record, target, args))
        result.append(record)
    return result


def _verified(raw, check):
    return {"version": 1, "rows": _rows(raw, check)}


def inspect(raw, *, mode=coach_feedback.MODE):
    """Return only fixed categories, counts and request positions from verified coach histories."""
    try:
        return _verified(raw, coach_followup.audit(raw, mode=mode))
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        raise ValueError("cannot verify coach recurrence") from None


def summarize(views):
    rows = [r for v in views for r in v["rows"]]
    links = [r for r in rows if r["source"] is not None]
    added = [r for r in links if not r["any_exact"]]
    return {
        "runs": len(views),
        "with_hints": sum(bool(v["rows"]) for v in views),
        "hints": len(rows),
        "with_recurrence": sum(any(r["source"] is not None for r in v["rows"]) for v in views),
        "recurrent_calls": len(links),
        "exact_latest": sum(r["exact"] for r in links),
        "without_exact_predecessor": len(added),
        "same_target_without_exact": sum(r["target"] == "same" for r in added),
        "by_target": dict(sorted(Counter(r["target"] for r in links).items())),
        "by_code": dict(sorted(Counter(r["code"] for r in links).items())),
        "maximum_depth": max((r["depth"] for r in rows), default=0),
    }
