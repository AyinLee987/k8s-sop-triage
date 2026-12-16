"""Prepare single-field JSON repairs from pending arguments, without running the tools."""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import (
    log_arguments,
    log_retry,
    query_arguments,
    query_review,
    tool_evidence,
)

_FIELDS = {
    "filter": "日志包含条件",
    "exclude_filter": "日志排除条件",
    "start_time": "开始时间",
    "end_time": "结束时间",
    "filter_pattern": "表格文本筛选",
    "label_selector": "标签选择器",
}
_REASONS = {
    "unquoted": "可预览只补一对双引号的修正稿。请先确认取值和范围。",
    "already_issued": "补上引号后的参数与先前请求相同。先核对已有回包。",
    "batch_collision": "补上引号后与同批请求或另一修正稿重复。请先核对这批请求。",
    "check_repaired": "补上引号后仍有查询风险。",
}


@dataclass(frozen=True)
class Correction:
    number: int
    key: str
    reason: str
    prior: tuple[int, ...] = ()
    params: dict | None = field(default=None, repr=False)
    quoted: str | None = field(default=None, repr=False)


def describe(key, reason):
    name = _FIELDS[key]
    if reason == "missing_value":
        return name + "缺少值。请先核对原意，不代填空值。"
    return name + "的字符串值缺少双引号。" + _REASONS[reason]


def diagnose(fn):
    name, text = fn["name"], fn["arguments"]
    if name == log_retry.TOOL:
        return log_arguments.diagnose(text)
    if kind := query_review.TOOLS.get(name):
        return query_arguments.diagnose(kind, text)
    return None


def _matches(name, target, requests):
    for number, (tool, params) in requests.items():
        if name != tool:
            continue
        # For logs the serializer can insert a missing null, while table/jq can omit it.
        if tool_evidence.parameters_match(name, target, params) or tool_evidence.parameters_match(
            name, params, target
        ):
            yield number


def corrections(messages, issued):
    """The caller already verified identity and order. Check all siblings before choosing any edit."""
    batch = messages[-1]["tool_calls"]
    offset = len(issued) - len(batch)
    faults = {}
    for number, req in enumerate(batch, offset + 1):
        fn = req["function"]
        if problem := diagnose(fn):
            key = problem.key if fn["name"] == log_retry.TOOL else problem.field
            faults[number] = (fn["name"], key, problem)
    if not faults:
        return
    names = {name for name, _, _ in faults.values()}
    requests = {}
    for msg in messages:
        for req in msg.get("tool_calls") or ():
            fn = req["function"]
            if fn["name"] in names:
                requests[issued[req["id"]]] = (fn["name"], query_review._object(fn["arguments"]))
    for number, (name, _, problem) in faults.items():
        if problem.quoted:
            requests[number] = (name, problem.params)
    for number, (name, key, problem) in faults.items():
        if not problem.quoted:
            # The diagnostic uses a null sentinel to check the other fields. Never propose it.
            yield Correction(number, key, "missing_value")
            continue
        matches = sorted(i for i in _matches(name, problem.params, requests) if i != number)
        prior = tuple(i for i in matches if i <= offset)
        if prior:
            yield Correction(number, key, "already_issued", prior)
        elif matches:
            yield Correction(number, key, "batch_collision")
        else:
            yield Correction(number, key, "unquoted", params=problem.params, quoted=problem.quoted)


def revised(messages, issued, edits):
    """Build only a temporary prefix for another round of checks. Preserve unrelated argument bytes."""
    last = messages[-1]
    batch = []
    for req in last["tool_calls"]:
        if quoted := edits.get(issued[req["id"]]):
            req = {**req, "function": {**req["function"], "arguments": quoted}}
        batch.append(req)
    return [*messages[:-1], {**last, "tool_calls": batch}]
