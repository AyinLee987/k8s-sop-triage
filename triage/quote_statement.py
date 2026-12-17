"""Review scoped v4 evidence sentences after a trusted in-memory batch.

The caller owns a fresh, verified session. No file or independent set of IDs
can attest that the frontend and receiver were captured together.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from triage import (
    diagnosis_draft,
    holmes_io,
    quote_batch_review,
    quote_grouped,
    quote_inquiry,
    quote_targets,
)

CLAIMS = {
    "entered": "这些请求都进入了报价方法。",
    "returned": "这些请求的报价方法都返回了 Unimplemented。",
    "registered": "这些请求的接收端都只注册了 shippingservice。",
    "continuous": "这些请求从报价方法、服务端拦截器、内层客户端到调用方都返回了 Unimplemented。",
    "recovery": "这些请求在报价方法、服务端拦截器、内层客户端和调用方的相邻返回记录中都没有从 Unimplemented 恢复为 OK。",
}
_UN = "Unimplemented"
_NAMES = ("报价方法", "服务端拦截器", "内层客户端", "调用方")
_RETURNS = ("method_return", "dispatch_return", "inner_client", "caller")


@dataclass(frozen=True, slots=True)
class Check:
    state: str
    claim: str
    cause: int
    evidence: int
    total: int
    confirmed: int
    refuted: int
    unknown: int
    replacement: str | None


def scope(n):
    return f"日志查询 #1 中有 {n} 笔 GET /cart 500 配对到了前端调用 GetQuote 收到 Unimplemented 的记录。"


def _matches(block, n):
    """The review unit is one frontend cause and one fixed request set."""
    if type(block) is not dict or not diagnosis_draft._v4(block):
        return None
    forms = {scope(n) + suffix: key for key, suffix in CLAIMS.items()}
    hits = []
    seen = set()
    for i, cause in enumerate(block["root_causes"]):
        for j, text in enumerate(cause["evidence"]):
            if text not in forms:
                # A second scoped claim with a stale page or malformed
                # denominator must not silently turn into an unreviewed item.
                if ("日志查询 #" in text and "GetQuote" in text) or any(s in text for s in CLAIMS.values()):
                    return None
                continue
            claim = forms[text]
            if cause["object"] != "frontend" or claim in seen or (hits and i != hits[0][0]):
                return None
            hits.append((i, j, claim))
            seen.add(claim)
    return hits or None


def _test(view, claim):
    """Tri-state. Only negative results have a counterexample text."""
    method = view["method_return"]
    skipped = view["handled"] == 0
    if claim == "registered":
        peer = view["registered"]
        if peer is None:
            return None, None
        if peer != "shippingservice":
            return False, f"该接收端只注册了 {peer}。"
        return True, None
    if skipped and claim != "recovery":
        return False, "报价方法的进入次数为 0。"
    if claim == "entered":
        return (True if view["handled"] == 1 or method is not None else None), None
    if claim == "returned":
        if method == "OK":
            return False, "报价方法返回 OK。"
        return (True if method == _UN else None), None
    codes = tuple(view[k] for k in _RETURNS)
    witness = "".join(f"{name}返回 {code}。" for name, code in zip(_NAMES, codes, strict=True) if code)
    if claim == "continuous":
        if "OK" in codes:
            return False, witness
    elif claim == "recovery":
        if any(codes[i : i + 2] == (_UN, "OK") for i in range(3)):
            return False, witness
    else:
        raise ValueError("unknown assertion")
    return (True if None not in codes else None), None


def _observed(group, batches, grouped):
    # Each tuple comes directly from the next verified dispatch after #1.
    # Do not allow a failed or an intervening call to shift the citations.
    if type(batches) is not tuple or type(grouped) is not bool:
        raise ValueError("invalid scope")
    available = {target.request: target for target in group.targets}
    values = {}
    for call, (requests, result) in enumerate(batches, 2):
        if type(requests) is not tuple:
            raise ValueError("invalid request batch")
        selected = tuple(available.pop(req) for req in requests)
        if grouped:
            result, refs = quote_grouped.unpack(list(requests), result)
        if not quote_batch_review.review(selected, result):
            raise ValueError("invalid batch")
        by_id = {t.request: t for t in selected}
        for pos, row in enumerate(result["rows"], 1):
            target = by_id[row["request"]]
            view = quote_inquiry.observations(target, {"all": row})
            if view is None:
                raise ValueError("inconsistent quote observation")
            if grouped:
                cluster, member = refs[target.request]
                location = f"第 {cluster} 组第 {member} 笔"
            else:
                location = f"第 {pos} 条"
            values[target] = (view, call, location)
    return values


def _check(group, values, i, j, claim):
    n = len(group.targets)
    confirmed = refuted = 0
    replacement = None
    for target in group.targets:
        if target not in values:
            continue
        view, call, location = values[target]
        verdict, fact = _test(view, claim)
        if verdict is True:
            confirmed += 1
        if verdict is False:
            refuted += 1
            if replacement is None:
                replacement = (
                    scope(n)
                    + f"其中第 {target.error_line}、{target.completion_line} 行对应补查 #{call} {location}。"
                    + fact
                )
    state = "counterexample" if refuted else "confirmed" if confirmed == n else "unknown"
    return Check(state, claim, i, j, n, confirmed, refuted, n - confirmed - refuted, replacement)


def inspect_report(block, first, batches, *, grouped=False):
    """Read all supported claims in source order against one verified transcript."""
    try:
        if len(first) != 2 or len(first[0]["tool_calls"]) != 1:
            return None
        (group,) = quote_targets.fresh(first)
        n = len(group.targets)
        if group.issued != 1 or n < 2 or not (hits := _matches(block, n)):
            return None
        values = _observed(group, batches, grouped)
        return tuple(_check(group, values, *hit) for hit in hits)
    except (AttributeError, IndexError, KeyError, ValueError, TypeError, OverflowError, RecursionError):
        return None


def inspect(block, first, batches, *, grouped=False):
    """Single-assertion interface. Do not choose one of several matches."""
    checks = inspect_report(block, first, batches, grouped=grouped)
    return checks[0] if checks and len(checks) == 1 else None


def _candidate(block, checks):
    if not checks or any(c.state == "unknown" for c in checks):
        return None
    changes = {c.evidence: c.replacement for c in checks if c.state == "counterexample"}
    if not changes:
        return None
    # Rebuild one path. A shared Python list elsewhere must remain unchanged.
    candidate = deepcopy(block)
    causes = candidate["root_causes"]
    index = checks[0].cause
    before = causes[index]["evidence"]
    items = [changes.get(j, item) for j, item in enumerate(before)]
    causes[index] = {**causes[index], "evidence": items}
    if not diagnosis_draft._v4(candidate):
        return None
    restored = list(items)
    for j in changes:
        restored[j] = before[j]
    causes[index]["evidence"] = restored
    if not holmes_io._same_json(candidate, block):
        return None
    causes[index]["evidence"] = items
    return candidate


def preview_report(block, first, batches, *, grouped=False):
    """One draft with all counterexamples. Withhold while any scoped claim is unresolved."""
    return _candidate(block, inspect_report(block, first, batches, grouped=grouped))


def preview(block, first, batches, *, grouped=False):
    """Return a single edit only for a single scoped assertion."""
    check = inspect(block, first, batches, grouped=grouped)
    return _candidate(block, (check,)) if check else None
