"""Review one scoped v4 evidence sentence after a trusted in-memory batch.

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


def _match(block, n):
    if type(block) is not dict or not diagnosis_draft._v4(block):
        return None
    forms = {scope(n) + suffix: key for key, suffix in CLAIMS.items()}
    hits = [
        (i, j, forms[e])
        for i, c in enumerate(block["root_causes"])
        for j, e in enumerate(c["evidence"])
        if e in forms
    ]
    if len(hits) != 1:
        return None
    i, j, claim = hits[0]
    if block["root_causes"][i]["object"] != "frontend":
        return None
    return i, j, claim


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


def inspect(block, first, batches, *, grouped=False):
    """A counterexample needs one witness. Confirmation needs a complete census."""
    try:
        if len(first) != 2 or len(first[0]["tool_calls"]) != 1:
            return None
        (group,) = quote_targets.fresh(first)
        n = len(group.targets)
        if group.issued != 1 or n < 2 or not (hit := _match(block, n)):
            return None
        i, j, claim = hit
        values = _observed(group, batches, grouped)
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
    except (AttributeError, IndexError, KeyError, ValueError, TypeError, OverflowError, RecursionError):
        return None


def preview(block, first, batches, *, grouped=False):
    """Return a candidate only after finding a specific contradiction. No in-place edits."""
    check = inspect(block, first, batches, grouped=grouped)
    if check is None or check.state != "counterexample":
        return None
    # Deepcopy retains shared sublists. Rebuild the path explicitly so
    # a Python alias can never change a different evidence field as well.
    candidate = deepcopy(block)
    causes = candidate["root_causes"]
    cause = causes[check.cause]
    items = list(cause["evidence"])
    items[check.evidence] = check.replacement
    causes[check.cause] = {**cause, "evidence": items}
    if not diagnosis_draft._v4(candidate):
        return None
    saved = items[check.evidence]
    items[check.evidence] = block["root_causes"][check.cause]["evidence"][check.evidence]
    if not holmes_io._same_json(candidate, block):
        return None
    items[check.evidence] = saved
    return candidate
