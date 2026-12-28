"""Audit displayed startup counters in the pinned Holmes learning histories.

The nominal window is for traffic, not drops or errors. A displayed zero is
neither a raw sample nor a statement about the whole path.
"""

import json
import re
from collections import Counter

from scripts import pod_metrics, redecision
from triage import tool_coach, tool_evidence, trajectory
from triage.boutique import SERVICES
from triage.holmes_io import parse_object

TOOL = "boutique_pod_metrics"
TITLE = "命名空间 boutique 各 Pod 的资源指标"
HEADER, RULE, _ = pod_metrics.table([], {}, {}, 15, legacy_window=True).splitlines()
NOTE = "网络计数取自 Pod 自己的网卡（eth0），只统计到达这块网卡或由它发出的包。数据来源：节点 kubelet 的 cAdvisor。"
PAIR = re.compile(r"(?:[0-9]+|-)/(?:[0-9]+|-)")


def table(body):
    """Require the historical column order, footnote, and one row per workload."""
    lines = body.strip().splitlines()
    seconds, _ = trajectory._metric_times(body)
    if (
        len(lines) != len(SERVICES) + 5
        or lines[:4] != [TITLE, "", HEADER, RULE]
        or not seconds
        or not lines[-1].startswith("说明：窗口 = 最近约 ")
        or "从容器启动算起" not in lines[-1]
        or not lines[-1].endswith(NOTE)
    ):
        raise ValueError("incomplete table or unverified counter scope")
    seen = set()
    zero = missing = positive = 0
    for line in lines[4:-1]:
        cells = [v.strip() for v in line.split("|")]
        if len(cells) != 12 or cells[0] or cells[-1]:
            raise ValueError("misaligned table row")
        obj = re.fullmatch(r"(.+)-[a-z0-9]{8,10}-[a-z0-9]{5}", cells[1])
        if not obj or obj[1] not in SERVICES or obj[1] in seen:
            raise ValueError("unverified or duplicate workload")
        seen.add(obj[1])
        if not all(PAIR.fullmatch(pair) for pair in cells[8:11]):
            raise ValueError("invalid packet or interface counter pair")
        values = (cells[9] + "/" + cells[10]).split("/")
        zero += values == ["0"] * 4
        missing += "-" in values
        positive += any(v != "-" and int(v) > 0 for v in values)
    return {
        "window_s": seconds,
        "objects": len(seen),
        "zero_rows": zero,
        "missing_rows": missing,
        "nonzero_rows": positive,
        "all_zero": zero == len(seen),
        "footnote": True,
    }


def observations(history):
    pages = []
    expected = sum(
        c["function"]["name"] == TOOL
        for m in history
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or []
    )
    for pos, call, reply in tool_coach._arrivals(history, latest_only=False):
        if call["function"]["name"] != TOOL:
            continue
        params = parse_object(call["function"]["arguments"])
        issue, body = tool_evidence.unpack(
            reply["content"], params, call["id"], TOOL, require_echo=True
        )
        requested = params.get("window_seconds")
        if (
            issue
            or reply.get("name") != TOOL
            or not tool_evidence.status_ok(reply, "success")
            or type(requested) is not int
            or requested <= 0
        ):
            raise ValueError("unverified metrics reply")
        pages.append({**pos, "requested_s": requested, **table(body)})
    if len(pages) != expected:
        raise ValueError("missing metrics reply")
    return pages


def audit():
    cases = {case: observations(history) for case, history, _ in redecision.histories()}
    pages = [p for group in cases.values() for p in group]
    if len(cases) != 24 or not all(cases.values()) or len(pages) != 36:
        raise ValueError("incomplete learning cohort")
    return {
        "cases": cases,
        "investigations": len(cases),
        "pages": len(pages),
        "objects": sum(p["objects"] for p in pages),
        "zero_pages": sum(p["all_zero"] for p in pages),
        "all_zero": all(p["all_zero"] for p in pages),
        "windows_s": dict(sorted(Counter(p["window_s"] for p in pages).items())),
        "footnote_pages": sum(p["footnote"] for p in pages),
    }


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
