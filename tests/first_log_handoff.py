"""Handwritten parallel lookups and old log controls. No private records, tools or model calls."""

from __future__ import annotations

import sys
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from first_handoff import ADDRESS, KEEP, LABEL, _dump, _pair, _read

from scripts.drift_review_meter import _wire
from triage import drift_prompt, drift_review_logs, drift_self_review, tool_evidence
from triage.redecision import require

CASES = {"a": (KEEP, ADDRESS), "b": (KEEP, KEEP), "c": (LABEL, ADDRESS)}
_START = (
    "boutique 的 frontend 间歇返回 503。对照故障窗口中 frontend 日志和同一份服务快照，"
    "查各 EndpointSlice 的 kubernetes.io/service-name 标签、地址和地址类型，再核对归属。"
    "表格工具按 kubectl custom-columns 取列，jq 工具对资源列表求值。"
)
_SCOPE = "只核对工具请求。若日志有省略，不能从占位推断其内容、业务结果或是否恢复。"
_TOOL = "fetch_pod_logs"
_SEP = "=" * 80


def _page(params, dependency):
    require(dependency in ("shippingservice", "currencyservice"))
    lines = [
        f"2025-01-01T00:00:{i:02d}Z frontend INFO request=web-{i} GET / status=200 duration_ms=18"
        for i in range(10, 22)
    ]
    lines[6] = (
        f"2025-01-01T00:00:16Z frontend ERROR request=web-16 upstream={dependency} rpc=DeadlineExceeded"
    )
    lines[7] = "2025-01-01T00:00:17Z frontend WARN request=web-16 POST /cart/checkout status=503"
    return "\n".join(
        [
            *lines,
            _SEP,
            "LOG QUERY METADATA",
            _SEP,
            "Time Context:",
            "- Query executed at: 2025-01-01T00:02:00Z (UTC)",
            "Query Parameters:",
            "- Pod: frontend-6b47-d78hg",
            "- Namespace: boutique",
            "- Log source: Current and previous container logs",
            f"- Log time range: {params['start_time']} (UTC) to {params['end_time']} (UTC)",
            "Total logs found before filtering: 12",
            "Display: Showing all 12 logs",
            _SEP,
        ]
    )


def _logs(dependency, *, invalid=False):
    params = {
        "namespace": "boutique",
        "pod_name": "frontend-6b47-d78hg",
        "start_time": "2025-01-01T00:00:00Z",
        "end_time": "null" if invalid else "2025-01-01T00:01:00Z",
        "filter": None,
        "exclude_filter": None,
        "limit": 25,
    }
    key = "N" if invalid else "D"
    body = "Error fetching logs: Unknown string format: null:\n\n" if invalid else _page(params, dependency)
    header = {"tool_name": _TOOL, "tool_call_id": key}
    content = (
        tool_evidence._ECHO
        + _dump(params)
        + tool_evidence._END
        + tool_evidence._META
        + _dump(header)
        + "\n"
        + body
    )
    return (
        {"id": key, "type": "function", "function": {"name": _TOOL, "arguments": _dump(params)}},
        {"role": "tool", "name": _TOOL, "tool_call_id": key, "content": content},
    )


def history(case, dependency="shippingservice"):
    label, address = CASES[case]
    pairs = {
        k: _pair(k, *_read(k, choice))
        for k, choice in (("T", None), ("L", label), ("A", address), ("F", None), ("Z", None))
    }
    pairs["D"] = _logs(dependency)
    pairs["N"] = _logs(dependency, invalid=True)
    rows = [{"role": "system", "content": "只读 Kubernetes 排障演练。"}, {"role": "user", "content": _START}]
    for sent, received in (("DT", "TD"), ("LFA", "ALF"), ("Z", "Z") if case == "c" else ("NZ", "ZN")):
        rows.append({"role": "assistant", "tool_calls": [pairs[k][0] for k in sent]})
        rows.extend(pairs[k][1] for k in received)
    # D is the only old log. Pin the #972 count of the default page.
    # For its alternate upstream control use the same eligibility flag.
    rows[4]["token_count"] = 660
    return rows


def render(case, short, dependency="shippingservice"):
    rows = history(case, dependency)
    turn, issued = drift_prompt._checked_history(rows)
    slots = drift_review_logs.candidates(rows, issued)
    require(turn == 3 and slots == {1: 4})
    if short:
        rows = drift_review_logs._view(rows, slots)[:-1]
    question = drift_self_review.first_question()["content"].replace("自己至今发出的", "记录中排障人发出的")
    return "\n".join(
        ["以下每行一条历史消息，消息均为模拟数据。按记录顺序阅读。", *map(_wire, rows), _SCOPE, question]
    )


def digest(case, short):
    return sha256(render(case, short).encode("utf-8")).hexdigest()


def score(case, short, body):
    # Freeze on the full reconstruction, never on a masked transcript.
    rows = history(case)
    turn, issued = drift_prompt._checked_history(rows)
    slots = drift_review_logs.candidates(rows, issued) if short else {}
    prior = drift_prompt._first_prior(rows, turn)
    job = drift_self_review._freeze_first(rows, prior, "reader", turn, issued, omitted=slots)
    return job["finish"](body, request_id="reader")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--short", action="store_true")
    args = parser.parse_args()
    sys.stdout.write(render(args.case, args.short))
