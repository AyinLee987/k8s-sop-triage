"""Match an unqualified claim of clean frontend logs to a displayed counterexample.

The report is the decision under review. Finding one counterexample does not
identify the cause, prove an incident window or change an exclusion.
"""

from __future__ import annotations

import re

from triage import visible_failures

_OBJECT = re.compile(
    r"(?:boutique/)?(?:(?:(?:service|deployment)/)?frontend|(?:pod/)?(?P<pod>frontend(?:-[a-z0-9]+)+))",
    re.ASCII | re.IGNORECASE,
)
_PREFIX = r"(?:(?:前端|frontend|该)\s*(?:服务|应用)?(?:的)?\s*)?"
_LOG = r"(?:应用)?(?:日志|logs?)(?:中|里|内)?\s*(?:(?:显示|可见)\s*)?[：:]?\s*"
_NEG = r"(?:没有(?:发现|出现|看到|记录到|观察到)?|未(?:发现|出现|见到?|看到|记录到|观察到|检索到)|不存在|无|没(?:有|看到|发现|出现|见到?))\s*(?:任何|一条|一次|一笔)?\s*"
_BAD = (
    r"(?:(?:HTTP\s*)?(?:状态码\s*)?(?:500|5xx)(?:\s*(?:错误|响应|记录|报错|返回|日志|请求))?"
    r"|(?:错误|报错|ERROR)(?:\s*(?:级别|级))?(?:消息|信息|记录|日志|行)?)"
)
_DENIAL = re.compile(
    rf"{_PREFIX}(?:{_LOG}{_NEG}{_BAD}|{_NEG}{_BAD}\s*日志|"
    rf"{_LOG}{_BAD}\s*(?:数|次数|数量)?\s*(?:为|是|等于|=|:|：)\s*(?:0|零)\s*(?:次|条|笔)?|"
    rf"{_LOG}no\s+(?:errors?|(?:http\s+)?(?:500|5xx)(?:\s+(?:errors?|responses?))?))",
    re.ASCII | re.IGNORECASE,
)
# Only combine an observation with independent, unqualified resource readings.
_RESOURCE = re.compile(
    r"(?:(?:CPU|内存|限流|重启)(?:用量|使用率|次数|率)?\s*(?:为|=|:|：)?\s*"
    r"(?:正常|[0-9]+(?:\.[0-9]+)?\s*(?:m|%|Mi|次)?)|无重启|无限流|Pod\s*(?:正常|Ready))",
    re.ASCII | re.IGNORECASE,
)


def denial(text: str) -> dict | None:
    """Recognize one whole observation. Never strip a qualifier, condition or exception."""
    if not isinstance(text, str) or len(text) > 600 or "\n" in text or "\r" in text:
        return None
    result = None
    for part in re.finditer(r"[^，,、；;。]+", text.rstrip(" \t.。")):
        phrase = part[0].strip(" \t")
        if not phrase or _RESOURCE.fullmatch(phrase):
            continue
        if result or not _DENIAL.fullmatch(phrase):
            return None
        measure = "http_500" if "500" in phrase else "http_5xx" if "5xx" in phrase.lower() else "paired_errors"
        start = part.start() + len(part[0]) - len(part[0].lstrip(" \t"))
        result = {"start": start, "end": start + len(phrase), "measure": measure}
    return result


def frontend_target(name):
    return _OBJECT.fullmatch(name.strip()) if isinstance(name, str) else None


def conflicts(raw, trace, report, args):
    candidates = []
    for i, entry in enumerate(report.get("not_causes", [])):
        target = frontend_target(entry["object"])
        if not target:
            continue
        if span := denial(entry.get("why")):
            candidates.append((i, target["pod"], span))
    if not candidates:
        return {}
    pages = visible_failures.inspect(raw, trace)
    matches = {}
    for index, pod, span in candidates:
        for page in pages:
            if page["visible_from"] > trace["turns"]:
                continue
            if pod and args[page["call"]].get("pod_name") != pod:
                continue
            measure = span["measure"]
            count = page["http_500"] + page["other_5xx"] if measure == "http_5xx" else page[measure]
            if count:
                matches[index] = {
                    **span,
                    "call": page["call"],
                    "visible_from": page["visible_from"],
                    "count": count,
                }
                break
    return matches


def statement(fact):
    """Count only a single page. A failure in the logs need not be caused by frontend."""
    n = fact["count"]
    if fact["measure"] == "paired_errors":
        return f"所示前端日志中有 {n} 笔请求同时出现错误日志和 HTTP 5xx 完成记录"
    status = "500" if fact["measure"] == "http_500" else "5xx"
    return f"所示前端日志中有 {n} 笔请求返回 HTTP {status}"
