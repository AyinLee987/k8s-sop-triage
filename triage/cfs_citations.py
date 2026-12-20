"""Locate a CPU claim at the report field and a unique visible Pod counter row.

No thresholds, container attribution or inferred latency. This is local review
metadata, not a request to delete an explanation or to allocate more CPU.
"""

from __future__ import annotations

import re
from unicodedata import normalize

from triage import claim_subject, trajectory

_COUNT = re.compile(
    r"(?<![\d.])(?P<pct>[1-9]\d?|100)%\((?P<hit>[1-9]\d{0,11})/(?P<total>[1-9]\d{0,11})(?:周期)?\)"
)
_EXCLUSIVE = re.compile(
    r"(?:只能(?:用|由|是)|只可能(?:由|是))(?:\d{1,6}m配额的)?(?:sidecar|边车|log-shipper)"
    r"(?:解释|导致|引起|受限|被限流)?(?:[。!,;]|$)"
)
_LIMIT = re.compile(r"(?:无法|不能|不足以|难以)(?:直接|单独)?(?:区分|分辨|确定|判断)")
_CONTAINER = re.compile(r"sidecar|边车|log-shipper")
_DOUBT = re.compile(r"[?\"“”‘’「」]|假设|举例|例如|不|并非|未必|无法|质疑|错误|撤回|否认|或是|而非|之说")
_METRIC = re.compile(
    r"(?:pod)?(?:cpu|cfs)?(?:被)?限流(?:周期)?(?:占比|比例)?(?:为|:)?"
    r"(?:(?:[0-9]{1,2}|100)%\(启动以来\)/)?"
)
_HEADER = "命名空间 boutique 各 Pod 的资源指标"


def _compact(s):
    return "".join(normalize("NFKC", s).lower().split()) if type(s) is str and len(s) <= 4096 else ""


def _alternatives(root, text):
    """Locate phrases for joint review. Do not rate their truth or the scope of a negation."""
    if _DOUBT.search(text) or not _EXCLUSIVE.search(text):
        return []
    found = []
    for n, alt in enumerate(trajectory._list(root.get("alternatives"))):
        why = _compact(trajectory._dict(alt).get("why_not_ruled_out"))
        if "pod" in why and _LIMIT.search(why) and _CONTAINER.search(why):
            found.append(n)
    return found


def _reference(root, item):
    text = _compact(item)
    names = trajectory.services(root["object"])
    if not text or len(names) != 1 or trajectory.services(item) != names or "限流" not in text:
        return None
    counts = list(_COUNT.finditer(text))
    if len(counts) != 1 or not text.startswith(names[0]):
        return None
    if not _METRIC.fullmatch(text[len(names[0]) : counts[0].start()]):
        return None
    m = counts[0]
    pct, hit, total = map(int, m.groups())
    if hit > total or pct != round(100 * hit / total):
        return None
    return names[0], hit, total


def _pages(raw, trace):
    conflicts = {}
    events = trajectory.observation_events(raw, conflicts=conflicts)
    if not events:
        return None
    history = trajectory.evidence_history(raw)
    ids = [
        c["id"]
        for m in history
        if m.get("role") == "assistant"
        for c in trajectory._list(m.get("tool_calls"))
    ]
    issued = {cid: i for i, cid in enumerate(ids, 1)}
    messages = {m["tool_call_id"]: m["content"] for m in history if m.get("role") == "tool"}
    pages = []
    for event in events:
        if event["tool"] != "boutique_pod_metrics" or event["status"] == "error":
            continue
        if (
            not event.get("pod_cpu")
            or event["call"] in conflicts
            or event not in trace.get("events", ())
            or not event.get("visible_from")
            or event["visible_from"] > trace["turns"]
        ):
            return None
        cid = raw["tool_calls"][event["call"] - 1]["tool_call_id"]
        content = messages[cid]
        lines = trajectory._log_body(content).splitlines()
        if (
            not lines
            or lines[0] != _HEADER
            or len(lines) < 5
            or lines[1].strip()
            or not lines[2].startswith("| Pod |")
        ):
            return None
        pods = {}
        rows = trajectory._metrics(content, pods)
        by_target = {v: k[1] for k, v in pods.items()}
        # The normalized target numbers may differ from those in the full history.
        numbers = {}
        end = False
        for number, line in enumerate(lines[4:], 5):
            if not line.startswith("|"):
                end = True
                continue
            if end:
                return None
            pod = line.split("|", 2)[1].strip()
            if pod in numbers:
                return None
            numbers[pod] = number
        for row in rows:
            pod = by_target[row["target"]]
            if pod not in numbers:
                return None
            pages.append(
                (
                    row,
                    pod,
                    {
                        "issued": issued[cid],
                        "call": event["call"],
                        "visible_from": event["visible_from"],
                        "line": numbers[pod],
                    },
                )
            )
    return pages


def inspect(raw, trace):
    """Map explicit CPU evidence to visible count pairs. Multiple matching calls remain unresolved."""
    if trace.get("state") not in ("review", "no_flags"):
        return []
    report = trajectory.parse_report(raw)
    if not report:
        return []
    out = []
    pages = None
    for index, root in enumerate(report["root_causes"]):
        if root.get("mechanism") != "cpu":
            continue
        for n, item in enumerate(trajectory._list(root.get("evidence"))):
            ref = _reference(root, item)
            if not ref:
                continue
            service, hit, total = ref
            if pages is None:
                pages = _pages(raw, trace)
                if not pages:
                    return []
            matches = [
                (pod, pos)
                for row, pod, pos in pages
                if (row["service"], row["throttled_periods"], row["periods"]) == ref
            ]
            if len(matches) != 1:
                continue
            pod, pos = matches[0]
            if claim_subject.resolution(root["object"], {pod}) == "unresolved":
                continue
            # A report may name both the owning ReplicaSet and its Pod.
            rs = re.compile(
                r"\b(?:replicaset|rs)\s+(" + re.escape(service) + r"-[a-z0-9]{8,10})(?![a-z0-9-])"
            )
            obj = root["object"].lower()
            if any(not pod.startswith(prefix + "-") for prefix in rs.findall(obj)):
                continue
            named = rs.sub("", obj)
            targets = re.findall(
                r"(?<![a-z0-9_-])" + re.escape(service) + r"-[a-z0-9-]+", named + " " + item.lower()
            )
            if any(t != pod for t in targets):
                continue
            out.append(
                {
                    **pos,
                    "answer_turn": trace["turns"],
                    "root": index,
                    "evidence": n,
                    "service": service,
                    "throttled": hit,
                    "periods": total,
                    "alternatives": _alternatives(root, _compact(item)),
                }
            )
    return out


def markdown(rows):
    lines = ["## 哪一行支持限流计数", ""]
    for row in rows:
        field = f"root_causes.{row['root']}"
        lines.append(
            f"- 第 {row['answer_turn']} 轮的 `{field}.evidence.{row['evidence']}` "
            f"与 {row['service']} 的 Pod 计数 {row['throttled']}/{row['periods']} 相符。"
            f"发出 #{row['issued']}，归档 #{row['call']}，第 {row['visible_from']} 轮可见，回包正文第 {row['line']} 行。"
        )
        for i in row["alternatives"]:
            lines.append(
                f"  请对照 `{field}.alternatives.{i}.why_not_ruled_out`。"
                "检查证据项中有关边车的唯一归因，是否与备选项中 Pod 数据难以区分归属的表述相容。"
            )
    return "\n".join(
        [*lines, "", "计数相符只能定位到 Pod 表。还需分别核对容器计数和同一请求的等待，暂不改动根因。"]
    )
