"""Describe the original answer's structure without printing or applying proposed edits."""

from __future__ import annotations

from collections import Counter

from scripts import cart_claim_review
from triage import decision_format


def collect(inputs, turn=None):
    rows = []
    counts = Counter()
    for label, messages in inputs:
        prefix, pending = cart_claim_review._select(messages, turn, require_reply=False)
        note = decision_format.inspect(pending)
        if not note:
            raise ValueError("unsupported pending message")
        number = 1 + sum(msg["role"] == "assistant" for msg in prefix)
        row = {"turn": number, **note}
        if label is not None:
            row["run"] = label
        rows.append(row)
        counts.update(
            runs=1,
            final=int(note["final"] == "complete"),
            batch=int(note["batch"] == "complete"),
            readable=int(note["readable"]),
            supported=int(note["scope_supported"]),
            strict=int(note["v4_filter"] is True),
            supported_strict=int(note["scope_supported"] and note["v4_filter"] is True),
            punctuation=int(note["punctuation"] is not None),
        )
    if not rows:
        raise ValueError("empty answer set")
    return {"version": 1, "mode": "answer_format", "counts": dict(counts), "reviews": rows}


_FINAL = {
    "missing": "未找到答复正文。",
    "malformed": "未能解析最后一份报告，需核对 JSON 和代码块边界。",
    "unstructured": "未识别最终结构化报告，可另行复核正文。",
    "nonfinal": "结构化报告之后还有内容，需核对最终决定。",
    "reported_error": "报告明确返回错误。",
    "incomplete_answer": "报告显示答复未正常完成。",
}
_REASONS = {
    "missing": "缺少字段",
    "extra": "含额外字段",
    "object": "应为对象",
    "text": "应为非空文字",
    "list": "核对列表和列表项类型",
    "choice": "超出支持的选项",
    "alternatives": "核对候选机制及区分依据",
    "exclusion": "核对排除对象和依据",
}


def _describe(row):
    if row["final"] != "complete":
        yield _FINAL[row["final"]]
    else:
        if row["batch"] == "invalid_claims":
            yield "批次不能提取根因，请核对根因列表、对象和原因。"
        if not row["readable"]:
            yield "轨迹复核不能读取根因、排除项或未解释项的结构。"
        if row["v4_filter"] is False:
            yield "以下字段不符合局部标点修订的严格结构条件。"
            for d in row["deviations"]:
                yield f"`{d['field']}` {_REASONS[d['reason']]}。"
            more = row["deviation_count"] - len(row["deviations"])
            if more:
                yield f"另有 {more} 处差异未逐项列出。"
    if row["framing"] == "multiple":
        yield "检测到多个代码块，不能把其中一个当作唯一报告。"
    if row["framing"] == "bare":
        yield "识别到裸 JSON 对象，v4 提示要求用 JSON 代码块收尾。"
    if issue := row["punctuation"]:
        kind = "检查引号转义" if issue["kind"] == "embedded_quotes" else "检查对象是否提前闭合"
        where = "、".join(f"第 {p['line']} 行第 {p['column']} 列" for p in issue["locations"])
        yield f"{kind}。原文位置为{where}。"
        if issue["ambiguous_pairs"]:
            indices = "、".join(str(i) for i in issue["ambiguous_pairs"])
            yield f"第 {indices} 对引号也可分成两项，需人工核对原意。"
        if issue["trailing_markers"]:
            yield "报告末尾还有协议标记，未自动删除。"


def render(data):
    c = data["counts"]
    lines = [
        "# 提交前检查报告格式",
        "",
        f"共 {c['runs']} 份待答消息。各项独立检查原文，不据此判断根因或改动评分。",
        "",
        "| 检查项 | 满足条件的份数 |",
        "| --- | ---: |",
        f"| 能读到最终 JSON 对象 | {c['final']} |",
        f"| 批次可提取根因列表 | {c['batch']} |",
        f"| 轨迹复核可读 | {c['readable']} |",
        f"| 可进入主诉证据复核 | {c['supported']} |",
        f"| 满足局部标点修订所用的 v4 结构条件 | {c['strict']} |",
        f"| 同时满足后两项 | {c['supported_strict']} |",
        "",
        f"有 {c['punctuation']} 份可定位疑似标点问题。行列从 1 开始，按原文字符计。没有采纳改稿。",
    ]
    found = False
    for row in data["reviews"]:
        messages = list(_describe(row))
        if not messages:
            continue
        found = True
        label = f"{row['run']} · " if "run" in row else ""
        lines.extend(["", f"## {label}第 {row['turn']} 轮", "", *(f"- {msg}" for msg in messages)])
    if not found:
        lines.extend(["", "没有发现上述格式差异。未检查证据是否充分或结论是否正确。"])
    return "\n".join(lines)
