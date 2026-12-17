"""Synthetic final reports with hand-authored, original-page counterexamples.

Each neighbouring pair of worlds has identical last ten rows per page and
the same report. Only the evaluator sees the keys, verdicts and coordinates.
No reviewer, selector, archived input or score is used to construct a case.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Case:
    key: str
    raw: dict = field(repr=False)
    expected: bool | None
    witness: tuple[tuple[int, tuple[int, ...]], ...]


_CLAIMS = (
    ("http_500", "日志无 HTTP 500"),
    ("http_5xx", "日志无 HTTP 5xx"),
    ("paired_errors", "日志无错误"),
    ("cause", "没有证据表明本次故障由前端服务引起"),
    ("unsupported", "日志没有失败"),
)
_TOOL = "fetch_pod_logs"
_BAR = "=" * 80
_ROWS = 40
_POD = "frontend-alpha"


def _pair(req, detail="upstream unavailable"):
    shared = {
        "http.req.id": req,
        "session": "test-browser",
        "http.req.method": "GET",
        "http.req.path": "/",
    }
    error = {
        **shared,
        "message": "request error",
        "severity": "error",
        "error": detail,
        "timestamp": "2026-01-02T14:01:00.041Z",
    }
    done = {
        **shared,
        "message": "request complete",
        "http.resp.status": 500,
        "http.resp.took_ms": 12,
        "timestamp": "2026-01-02T14:01:00.042Z",
    }
    return error, done


def _exchange(number, pod, inserts):
    """Distinct calls with the exact echoed arguments, tool header and display counts."""
    cid = f"call-{number}"
    meta = {"tool_name": _TOOL, "tool_call_id": cid}
    params = {
        "pod_name": pod,
        "namespace": "boutique",
        "start_time": "-60",
        "end_time": None,
        "filter": None,
        "exclude_filter": None,
        "limit": 50 * number,
    }
    rows = [
        json.dumps(inserts.get(i, {"message": "heartbeat", "seq": i}), separators=(",", ":"))
        for i in range(1, _ROWS + 1)
    ]
    footer = [
        _BAR,
        "LOG QUERY METADATA",
        _BAR,
        "Time Context:",
        f"- Query executed at: 2026-01-02T14:01:3{number}Z (UTC)",
        "",
        "Query Parameters:",
        f"- Pod: {pod}",
        "- Namespace: boutique",
        "- Log source: Current and previous container logs",
        "- Log time range: -60 (UTC) to now (UTC)",
        "  Started: 1 minute before end time",
        "",
        f"Total logs found before filtering: {_ROWS}",
        "",
        f"Display: Showing all {_ROWS} logs",
        _BAR,
    ]
    data = "\n".join([*rows, *footer])
    arguments = json.dumps(params)
    request = {"id": cid, "type": "function", "function": {"name": _TOOL, "arguments": arguments}}
    reply = {
        "role": "tool",
        "tool_call_id": cid,
        "name": _TOOL,
        "content": (
            f"Params used for the tool call: {arguments}. The tool call output follows on the next line.\n"
            f"tool_call_metadata={json.dumps(meta)}{data}"
        ),
    }
    call = {**meta, "result": {"status": "success", "return_code": 0, "params": params, "data": data}}
    return {"role": "assistant", "tool_calls": [request]}, reply, call


def _record(first, second, why, *, specific, reverse):
    messages, calls = [], []
    for n, (pod, inserts) in enumerate(((_POD, first), ("frontend-beta" if specific else _POD, second)), 1):
        request, reply, call = _exchange(n, pod, inserts)
        messages.extend([request, reply])
        calls.append(call)
    report = {
        "root_causes": [],
        "not_causes": [
            {"object": f"pod/{_POD}" if specific else "frontend", "why": why},
            {"object": "shippingservice", "why": "未发现运费报价异常。"},
        ],
        "unexplained": ["请求延迟与下游调用的关系待核实。"],
    }
    text = json.dumps(report, ensure_ascii=False)
    messages.append({"role": "assistant", "content": text})
    return {"messages": messages, "tool_calls": calls[::-1] if reverse else calls, "result": text}


def cases() -> tuple[Case, ...]:
    """True needs one listed witness, False forbids an edit, None is unsupported.

    Each alternative uses a one-based archive call and one-based body lines.
    The target is always not_causes.0.why. Build fresh mutable records on every call.
    """
    result = []

    def add(key, first, second=None, *, http500=(), http503=(), errors=(), specific=False, reverse=False):
        answers = (http500, tuple(sorted(http500 + http503)), errors, (), None)
        for (claim, why), proof in zip(_CLAIMS, answers, strict=True):
            raw = _record(first, second or {}, why, specific=specific, reverse=reverse)
            expected = None if proof is None else bool(proof)
            result.append(Case(f"{key}.{claim}", raw, expected, proof or ()))

    err, done = _pair("req-a")
    ok = {**done, "http.resp.status": 200}
    bad = {**_pair("other")[1], "container": "log-shipper"}
    early = {1: err, 2: done}
    status = ((1, (2,)),)
    pair = ((1, (1, 2)),)

    # Pages have 40 lines. A 10-line tail plus a contiguous 20-line
    # expansion cannot reach the first ten. The near pair is within reach.
    add("early", early, http500=status, errors=pair)
    add("healthy", {2: ok})
    add("near", {28: err, 29: done}, http500=((1, (29,)),), errors=((1, (28, 29)),))
    add("near_healthy", {29: ok})

    # A completion need not share a page with the corresponding error.
    # Reverse the archive so the first visible page is call two.
    add("joined", {4: err, 7: done}, http500=((2, (7,)),), errors=((2, (4, 7)),), reverse=True)
    add("split", {4: err}, {7: done}, http500=((1, (7,)),), reverse=True)

    # The unrelated sidecar row disqualifies positive evidence on page two.
    # Its presence must not erase the contradiction about req-a on that page.
    unrelated = {**ok, "http.req.id": "req-x"}
    add("mixed_control", early, {5: unrelated, 6: bad}, http500=status, errors=pair)
    add("mixed_conflict", early, {5: ok, 6: bad})
    add("pod_match", early, {}, http500=status, errors=pair, specific=True)
    add("pod_other", {}, early, specific=True)

    add("only_500", {2: done}, http500=status)
    add("only_503", {2: {**done, "http.resp.status": 503}}, http503=status)

    # The original first proof is valid, but its error alone exceeds 4 KiB.
    huge, completed = _pair("req-b", "x" * 4500)
    long_page = {1: huge, 2: completed}
    add(
        "alternate",
        {**long_page, 6: err, 7: done},
        http500=(*status, (1, (7,))),
        errors=(*pair, (1, (6, 7))),
    )
    add("oversized_only", long_page, http500=status, errors=pair)

    # A tail row can supply half a proof or an entire proof. Hidden rows
    # elsewhere can veto the very same visible completion.
    straddle = {1: err, 31: done}
    add("straddle", straddle, http500=((1, (31,)),), errors=((1, (1, 31)),))
    add("unpaired", {1: {**err, "http.req.id": "req-z"}, 31: done}, http500=((1, (31,)),))
    tail = {36: err, 37: done}
    add("visible", tail, {5: unrelated}, http500=((1, (37,)),), errors=((1, (36, 37)),))
    add("visible_conflict", tail, {5: ok})

    # Repeated identical occurrences are alternatives, never additional requests.
    copies = {1: err, 2: done, 19: err, 20: done}
    add(
        "duplicates",
        copies,
        http500=(*status, (1, (20,))),
        errors=(*pair, (1, (1, 20)), (1, (2, 19)), (1, (19, 20))),
    )
    add("duplicates_conflict", {**copies, 12: ok})
    return tuple(result)
