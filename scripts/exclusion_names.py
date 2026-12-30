"""R292. Screen the final exclusion list using only names and evidence vocabulary.

A row is a review candidate, not a determination that the report ruled out a
service, a particular failure or an entire incident. Preserve source row order.
"""

import re

from triage import holmes_io, trajectory

# Count distinct families in the reason only. Both positive and negative
# observations count. Many words in the same family still give just one hit.
SIGNALS = {
    "resource": r"资源|限流|配额|内存|核数|负载|\b(?:cpu|cfs|memory|quota|oom(?:killed)?|throttl\w*|resources?)\b",
    "log": r"日志|报错|错误|异常栈|堆栈|\b(?:logs?|errors?|warn(?:ing)?|exception|5xx|5\d\d)\b",
    "probe": r"存活|就绪|探针|健康检查|重启|\b(?:liveness|readiness|ready|probes?|restarts?|healthy)\b",
    "change": r"变更|版本|换版|发布|更新|改动|滚动|回滚|镜像|\b(?:changes?|versions?|revision|rollout|image|release)\b",
}


def inspect(answer):
    """Return one entry per not_causes row, including rows with no known service."""
    report, status = holmes_io.diagnosis_block(answer)
    if report is None:
        return {"status": status, "roots": [], "rows": []}
    if trajectory.parse_report({"answer": report}) is None or any(
        not isinstance(item.get("why", ""), str)
        for item in report.get("not_causes", [])
    ):
        return {"status": "malformed", "roots": [], "rows": []}

    roots = list(
        dict.fromkeys(
            name
            for item in report["root_causes"]
            for name in trajectory.object_services(item["object"])
        )
    )
    rows = []
    for index, item in enumerate(report.get("not_causes", []), 1):
        a = trajectory.object_services(item["object"])
        b = [name for name in a if name not in roots]
        signals = [
            name
            for name, pattern in SIGNALS.items()
            if re.search(pattern, item.get("why", ""), re.IGNORECASE | re.ASCII)
        ]
        # The original group can contain multiple services even if B leaves one.
        c = b.copy() if len(a) > 1 or len(signals) >= 2 else []
        rows.append({"index": index, "signals": signals, "A": a, "B": b, "C": c})
    return {"status": status, "roots": roots, "rows": rows}
