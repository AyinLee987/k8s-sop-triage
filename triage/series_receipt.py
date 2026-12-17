"""Relate a caller-authorized payment fetch to a specific pending checkout series.

Local trusted process only. Never issue a request, infer individual pairings,
or treat absent entries in a particular fetch as a service-wide absence.
"""

from __future__ import annotations

import weakref
from dataclasses import dataclass

from triage import (
    cart_claim,
    dispatch_review,
    holmes_io,
    log_delivery,
    series_coverage,
    series_followup,
)

_require = dispatch_review._require
_BUCKETS = {"inside", "endpoint", "clock_conflict", "other"}


def _state(entries, unknown, required):
    if entries + unknown < required:
        return "too_few"
    if entries < required:
        return "clipped"
    return "check_links"


def _assess(note, count):
    _require(type(count) is int and count >= 5 and count % 2 == 1)
    _require(note["check"] == "payment_entries" and note["multiple_containers"] is False)
    _require(note["current"] == note["previous"] == "read")
    _require(type(note["previous_rows"]) is int and note["previous_rows"] == 0)
    for key, size in (("visible", "shown"), ("hidden", "omitted")):
        group = note[key]
        _require(group.keys() == _BUCKETS and all(type(v) is int and v >= 0 for v in group.values()))
        _require(type(note[size]) is int and sum(group.values()) == note[size])
        _require(group["clock_conflict"] == 0)
    _require(type(note["current_rows"]) is type(note["total"]) is int)
    _require(note["shown"] > 0 and note["shown"] + note["omitted"] <= note["total"] == note["current_rows"])
    visible, hidden = note["visible"], note["hidden"]
    included = visible["inside"] + hidden["inside"]
    return {
        "samples": count,
        "page_entries": visible["inside"],
        "omitted_rows": note["omitted"],
        "hidden_entries": hidden["inside"],
        "endpoints": visible["endpoint"] + hidden["endpoint"],
        "page_only": _state(visible["inside"], note["omitted"], count),
        "after_capture": _state(included, 0, count),
        "shortfall": max(0, count - included),
    }


@dataclass(frozen=True, repr=False)
class Pending:
    """Local binding to one caller request. No history, target or draft retained."""

    _request: weakref.ReferenceType
    _arguments: bytes
    _context: bytes

    def review(self, history, pending, request, call, message, receipt):
        """Validate the original choice and its exact tool reply. Return only coordinates and counts."""
        try:
            _require(type(receipt) is log_delivery.Receipt and self._request() is request)
            _require(self._context == log_delivery._hash([*history, pending]))
            _require(self._arguments == log_delivery._read(request)[0])
            note = receipt.visible(request, call, message)
            _require(note)
            draft = series_followup.preview(history, pending)
            _require(draft and holmes_io._same_json(call.result.params, draft.params))
            ((basis, values),) = series_coverage._lists(cart_claim._report(pending))
            _require(draft.summary["basis"] == basis)
            counts = _assess(note, len(values))
            _require(self._context == log_delivery._hash([*history, pending]))
            return {"turn": draft.summary["turn"], "basis": basis, **counts}
        except dispatch_review._INVALID:
            return None


def prepare(history, pending, request):
    """Before the host dispatches, require its new request to match both original time bounds and target."""
    try:
        draft = series_followup.preview(history, pending)
        if not draft:
            return None
        fingerprint, params = log_delivery._read(request)
        _require(holmes_io._same_json(draft.params, params))
        _, ids = dispatch_review._inventory([*history, pending])
        _require(request.id not in ids)
        return Pending(weakref.ref(request), fingerprint, log_delivery._hash([*history, pending]))
    except dispatch_review._INVALID:
        return None


def describe(data):
    if not data:
        return ""
    result = (
        f"第 {data['turn']} 轮，按 UTC 核对所列 {data['samples']} 笔间隔。本次补查的展示部分有 "
        f"{data['page_entries']} 条窗内支付入口，省略的 {data['omitted_rows']} 行中有 "
        f"{data['hidden_entries']} 条。终点另计 {data['endpoints']} 条。"
    )
    if data["after_capture"] == "too_few":
        return (
            result + f"即使每条入口只用一次且都能正确配对，仍至少缺 {data['shortfall']} 条。"
            "这批记录不足以逐笔复核。请核对时区、实例和日志覆盖范围，不能据此判断支付未发生。"
        )
    return result + "入口行数达到样本数，仍可能有重复行或其他订单。请按订单标识核实两端事件，再判断能否复算。"
