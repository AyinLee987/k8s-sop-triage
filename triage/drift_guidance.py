"""Fixed follow-up cautions for one verified batch. No raw candidate is returned or dispatched."""

from __future__ import annotations

import json

from triage import dispatch_draft, drift_repair, drift_revision
from triage.dispatch_review import _require

_MARK = "【改稿前核对】"
_NOTES = {
    "quotes": "仅补已有值的双引号。保留原筛选和取值范围，先核对是否仍需查询。",
    "address": "若重查，只去掉地址上的 .ip，保留原范围和已请求的端口、就绪字段。",
    "confirm_window": "先确认是否要滚动窗口。仅在确需回看最近一段时才考虑开放终点，固定告警时段要核实具体边界。",
    "confirm_all_ports": "若要全部服务端口和选择器，请核对 .spec.ports[*].port 和 .spec.selector.app。缺少 app 值不能排除其他选择器。",
    "confirm_revision_query": "若需另用 jq，请先确认工具可用和权限。按完整键读取发布序号，保留对象名、原范围和其余列。",
    "review_row_filter": "文本筛选作用于整行。换工具或改变列可能改变命中对象，先核对筛选意图。",
}
_CONFIRM = {
    "quotes": [],
    "address": [],
    "confirm_window": ["end_time"],
    "confirm_all_ports": ["service_port"],
    "confirm_revision_query": ["tool"],
}


def _candidate(prefix, row):
    check = row["check"]
    if check == "confirm_revision_query":
        plan = drift_repair.preview_revision_query(prefix, issued=row["issued"], compacted=False)
        _require(plan.state == check and plan.params)
        return {"name": plan.summary()["tool"], "arguments": json.dumps(plan.params, allow_nan=False)}
    if check == "confirm_all_ports":
        draft = drift_repair.preview_all_service_ports(prefix, issued=row["issued"], compacted=False)
    elif check == "confirm_window":
        draft = dispatch_draft.preview_open_log_end(prefix, position=row["position"])
    else:
        _require(check in ("quotes", "address"))
        draft = dispatch_draft.prepare(prefix, static_checks=True)
    _require(draft.state == "ready" and draft.positions == (row["position"],))
    return draft.message["tool_calls"][row["position"] - 1]["function"]


def _notes(prefix, turn):
    # Only the original draft and earlier evidence. New receipts do not justify a proposal.
    report = drift_repair.inspect(prefix, compacted=False)
    _require(report["state"] == "ready" and report["turn"] == turn)
    notes = {}
    for row in report["actions"]:
        check, number = row["check"], row["issued"]
        if check == "shared_revision_query":
            source = row["same_as_issued"]
            _require(source in notes and source < number)
            notes[number] = f"可与 #{source} 核对同一份拟议查询，勿重复发出。"
        elif check == "review_row_filter":
            notes[number] = _NOTES[check]
        elif check in _CONFIRM:
            review = drift_revision.compare(
                prefix, compacted=False, issued=number, replacement=_candidate(prefix, row)
            )
            _require(review["state"] == "compared" and review["position"] == row["position"])
            _require(review["turn"] == turn and review["issued"] == number)
            _require(review["before"] == [row["kind"]] and not review["after"])
            _require(not review["peers_changed"] and not review["changes"])
            _require(review["confirm"] == _CONFIRM[check])
            _require(review["tool_changed"] == (check == "confirm_revision_query"))
            _require(review.get("verified_edit") == ("drop_ip" if check == "address" else None))
            notes[number] = _NOTES[check]
    return notes
