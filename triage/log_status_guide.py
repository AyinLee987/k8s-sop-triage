"""A single completion-only citation for an already refuted, explicit status denial."""

from __future__ import annotations

from triage import log_coverage, trajectory, visible_claims


def _eligible(raw, rows, source, screen, fact, pod):
    measure = fact["measure"]
    available = source.first.union(screen.indexes)
    target = None
    for req in source.requests:
        row = rows[req.page]
        if req.status < 500 or (measure == "http_500" and req.status != 500):
            continue
        if pod and raw["tool_calls"][row["call"] - 1]["result"]["params"]["pod_name"] != pod:
            continue
        if any((req.page, i) in available for i in req.done):
            # A visible witness to the same statement already suffices.
            return None
        if (
            req.error
            and row["call"] == fact["call"]
            and row["visible_from"] == fact["visible_from"]
            and fact["completion_line"] - 1 in req.done
        ):
            target = req
    if target is None:
        return None

    # Do not split a potentially usable pair, even one with a shorter
    # equivalent representation on another retained page. The threshold is
    # the raw error line alone, not citation overhead or remaining capacity.
    for req in source.requests:
        if req.number == target.number:
            for i in req.error:
                if (req.page, i) in available or len(source.lines[req.page][i].encode("utf8")) <= source.cap:
                    return None
    point = (target.page, fact["completion_line"] - 1)
    size = screen.bytes + source.cost(point) - int(not screen.indexes)
    return (point, size) if size <= source.cap else None


def supplement(raw, rows, source, screen):
    """One extra row at most. Never replace an entry or change the full-report decision."""
    if len(screen.indexes) >= 2 * source.n or screen.bytes >= source.cap:
        return None
    if not any(req.error and req.status >= 500 for req in source.requests):
        return None
    report = trajectory.parse_report(raw)
    if not report:
        return None
    claims = []
    for index, item in enumerate(report.get("not_causes", [])):
        target = visible_claims.frontend_target(item.get("object"))
        span = visible_claims.denial(item.get("why"))
        if target and span and span["measure"] in ("http_500", "http_5xx"):
            claims.append((index, target["pod"], span))
    if not claims:
        return None
    coverage = log_coverage.inspect(raw, trajectory.review(raw))
    facts = {
        item["claim"]: item["counterexample"]
        for item in (coverage or {}).get("items", [])
        if item.get("counterexample") and item.get("service") == "frontend" and item.get("field") == "why"
    }
    for index, pod, span in claims:
        fact = facts.get(f"not_causes.{index}")
        if not fact or not all(fact.get(k) == v for k, v in span.items()):
            continue
        choice = _eligible(raw, rows, source, screen, fact, pod)
        if choice:
            point, size = choice
            return point, size, {"claim": index + 1, "measure": span["measure"]}
    return None
