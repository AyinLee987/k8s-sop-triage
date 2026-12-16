"""Review ordered client spans for ONE independently isolated GetQuote call.

The caller verifies the call boundary, deduplicates by span identity and supplies
the recording contract. Never infer completeness from the number of spans.
Earlier attempts must have failed in this sequential native-retry model.
"""

from __future__ import annotations

from triage.frontend_events import RPC_CODES

_CODES = frozenset(RPC_CODES.split("|")) | {"OK"}
_SCOPES = ("logical", "attempt", "either", "unknown")


def review(view):
    """Accept only a minimal status projection. No case, HTTP, receiver or injection labels.

    'either' requires independent verification that exactly one of the two
    recording mechanisms was used. Use 'unknown' for arbitrary instrumentation.
    """
    if type(view) is not dict or set(view) != {"scope", "complete", "spans"}:
        return None
    scope, complete, spans = view["scope"], view["complete"], view["spans"]
    if (
        type(scope) is not str
        or scope not in _SCOPES
        or type(complete) is not bool
        or type(spans) is not list
        or len(spans) > 128
        or any(type(s) is not str or s not in _CODES for s in spans)
        or (complete and not spans)
        or (scope == "logical" and len(spans) > 1)
        or (scope != "unknown" and "OK" in spans[:-1])
    ):
        return None
    by_attempt = scope == "attempt" or (scope == "either" and len(spans) > 1)
    exact = complete and by_attempt
    final = spans[-1] if complete and scope != "unknown" else None
    if scope == "unknown":
        check = "instrumentation"
    elif not complete:
        check = "coverage"
    elif not exact:
        check = "attempt_events"
    else:
        check = "arrival"
    return {
        "observed_spans": len(spans),
        "attempts": len(spans) if exact else None,
        "failed_attempts": sum(s != "OK" for s in spans) if exact else None,
        "final": final,
        "recovered": (final == "OK" and len(spans) > 1) if exact else None,
        "next_check": check,
    }


def describe(note):
    if not note:
        return ""
    parts = [f"这笔 GetQuote 有 {note['observed_spans']} 条可见的客户端追踪。"]
    if note["final"] is not None:
        parts.append(f"最终状态为 {note['final']}。")
    if note["attempts"] is not None:
        parts.append(f"客户端共尝试 {note['attempts']} 次，失败 {note['failed_attempts']} 次。")
        if note["recovered"]:
            parts.append("前面发生过失败，后续尝试成功。")
    else:
        parts.append("尚不能确定尝试次数。")
    parts.append(
        {
            "instrumentation": "先确认采集组件按整次调用记录还是逐次记录，以及有无重复采集。",
            "coverage": "核对采样、导出丢失及已结束的客户端尝试事件。",
            "attempt_events": "核对逐次的客户端开始与结束事件。单条记录不能排除重试。",
            "arrival": "逐次核对接收端到达与方法入口。客户端计数无法证明服务端执行次数。",
        }[note["next_check"]]
    )
    return "".join(parts)
