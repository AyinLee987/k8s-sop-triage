"""Fixed follow-up cautions for one verified batch. No raw candidate is returned or dispatched."""

from __future__ import annotations

import json

from triage import (
    decision_endpoints,
    decision_selectors,
    drift_prompt,
    drift_repair,
    drift_revision,
)
from triage.dispatch_review import _require

_MARK = drift_prompt._GUIDANCE
_NESTED_PORTS = "原查询还把 .ports 写在端点下。若仍需端口，请从各端点所属的切片核对。仅凭端口号不能确认协议。"
_NOTES = {
    "quotes": "仅补已有值的双引号。保留原筛选和取值范围，先核对是否仍需查询。",
    "address": "若重查，只去掉地址上的 .ip，保留原范围和已请求的端口、就绪字段。",
    "confirm_window": "先确认是否要滚动窗口。仅在确需回看最近一段时才考虑开放终点，固定告警时段要核实具体边界。",
    "confirm_all_ports": "若要全部服务端口和选择器，请核对 .spec.ports[*].port 和 .spec.selector.app。缺少 app 值不能排除其他选择器。",
    "confirm_revision_query": "若需另用 jq，请先确认工具可用和权限。按完整键读取发布序号，保留对象名、原范围和其余列。",
    "review_row_filter": "文本筛选作用于整行。换工具或改变列可能改变命中对象，先核对筛选意图。",
}
_FIELD = "先核对字段名、比较符和取值。只有确认无需字段限制时才单独移除该条件。"
_LABEL = "标签条件匹配带有 null 键的对象。"
_FILTER = "文本条件只保留含小写 null 的行。"
_CONFIRM = {
    "quotes": [],
    "address": [],
    "confirm_window": ["end_time"],
    "confirm_all_ports": ["service_port"],
    "confirm_revision_query": ["tool"],
}


def _selector(request):
    """Only disambiguate coexisting literal tokens. Do not remove or execute a filter."""
    params = decision_selectors._draft(request)
    _require(params)
    if params["field_selector"] != "null":
        return None
    extra = _LABEL if params.get("label_selector") == "null" else ""
    if params.get("filter_pattern") == "null":
        extra += _FILTER
    return _FIELD + extra if extra else None


def _port_notes(history, turn, address_errors):
    """A field in the original request need not have been reached before the address error."""
    notes = {}
    for request, observation in decision_endpoints.observations(history, latest_only=True):
        shape = request.shape
        if (
            request.call in address_errors
            and request.turn == turn
            and observation.get("visible_from") == turn + 1
            and observation.get("address_state") == "exact"
            and shape
            and shape.port_key
            and shape.slice_key is None
        ):
            _require(request.call not in notes)
            notes[request.call] = _NESTED_PORTS
    return notes


def _notes(prefix, turn):
    # Only the original draft and earlier evidence. New receipts do not justify a proposal.
    batch = drift_repair._Batch(prefix)
    candidates = {}
    report = drift_repair._inspect(batch, candidates=candidates)
    _require(report["state"] == "ready" and report["turn"] == turn)
    notes = {}
    for row in report["actions"]:
        check, number = row["check"], row["issued"]
        if check == "shared_revision_query":
            source = row["same_as_issued"]
            _require(source in notes and source < number)
            notes[number] = f"可与 #{source} 核对同一份拟议查询，勿重复发出。"
        elif check == "review" and row["kind"] == "invalid_field_selector":
            request = prefix[-1]["tool_calls"][row["position"] - 1]
            if caution := _selector(request):
                notes[number] = caution
        elif check == "review_row_filter":
            notes[number] = _NOTES[check]
        elif check in _CONFIRM:
            candidate = candidates[number]
            if check == "confirm_revision_query":
                _require(candidate.state == check and candidate.params)
                candidate = {
                    "name": candidate.summary()["tool"],
                    "arguments": json.dumps(candidate.params, allow_nan=False),
                }
            else:
                _require(isinstance(candidate, drift_repair._Batch))
            review = drift_revision._compare(batch, issued=number, replacement=candidate)
            _require(review["state"] == "compared" and review["position"] == row["position"])
            _require(review["turn"] == turn and review["issued"] == number)
            _require(review["before"] == [row["kind"]] and not review["after"])
            _require(not review["peers_changed"] and not review["changes"])
            _require(review["confirm"] == _CONFIRM[check])
            _require(review["tool_changed"] == (check == "confirm_revision_query"))
            _require(review.get("verified_edit") == ("drop_ip" if check == "address" else None))
            notes[number] = _NOTES[check]
    return notes
