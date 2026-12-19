"""Optional public page assertions at the existing Holmes pre-dispatch boundary.

One observer per fresh investigation. The host must reserve prompt headroom
and keep any detached prompt out of the actual history. No tools or I/O.
"""

from __future__ import annotations

from copy import deepcopy

from triage import (
    cart_request_review,
    cart_stream,
    decision_assertion,
    dispatch_response,
    dispatch_review,
    drift_prompt,
    holmes_io,
    tool_coach,
)
from triage.decision_drift_observer import DriftObserver

_MARK = drift_prompt._ASSERTION


def _label(n):
    return (
        f"\n\n{_MARK}本页按发出顺序编号为 #{n}。仅在下一步仍要调用工具且能确定本页已显示的 "
        "request complete 行中是否有 http.resp.status 等于 500 时，可在同一条助手消息的公开正文中"
        f"只写一个标记。有则写 [[shown:some:http_500:issued={n}]]，没有则写 [[shown:none:http_500:issued={n}]]。"
        "只选一页。不确定时跳过。无需额外调用。"
    )


def _labels(numbers, compact):
    """Numbers are issue positions, ordered here by actual delivery."""
    if not numbers or type(compact) is not bool:
        return {}
    if not compact:
        return {n: _label(n) for n in numbers}
    labels = {n: f"\n\n{_MARK}本页发出号 #{n}。" for n in numbers}
    key = str(numbers[0]) if len(numbers) == 1 else "N"
    select = "N 换成所选页的发出号。" if len(numbers) > 1 else ""
    labels[numbers[-1]] += (
        "若下一步仍调用工具，可任选一页，只核对已显示的 request complete 行。"
        "若有 http.resp.status 等于 500，公开正文只写 "
        f"[[shown:some:http_500:issued={key}]]。没有则写 [[shown:none:http_500:issued={key}]]。"
        + select
        + "不确定就跳过，无需额外调用。"
    )
    return labels


def _prepare(history, limit, *, compact_labels=False):
    if type(limit) is not int or limit <= 0:
        return None
    turn, issued = dispatch_review._inventory(history, complete=True)
    if not holmes_io._same_json(history, history) or any(
        ("token_count" in m and not holmes_io.valid_counter(m["token_count"]))
        or any(k in str(m.get("content", "")) for k in (_MARK, drift_prompt._MARK))
        for m in history
    ):
        return None
    targets = {}
    for pos, req, reply in tool_coach._arrivals(history):
        # No inspection of response codes or availability of a counterexample.
        if cart_request_review._page(req, reply, fill_log_default=True):
            dispatch_review._require(pos["turn"] == turn and reply.keys() <= drift_prompt._REPLY_FIELDS)
            targets[reply["tool_call_id"]] = pos["issued"]
    numbers = [
        targets[m["tool_call_id"]] for m in history if m["role"] == "tool" and m["tool_call_id"] in targets
    ]
    labels = _labels(numbers, compact_labels)
    if not labels or sum(len(s.encode("utf8")) for s in labels.values()) > limit:
        return None
    copy = deepcopy(history)
    for m in reversed(copy):
        if m["role"] != "tool":
            break
        if suffix := labels.pop(issued[m["tool_call_id"]], None):
            m["content"] += suffix
            m.pop("token_count", None)
    dispatch_review._require(not labels)
    return {"through_turn": turn, "messages": copy}


class AssertionObserver(DriftObserver):
    """Keep assertions distinct from the actions of the pending tool batch."""

    def __init__(self, messages, *, allow_witness=False, **options):
        super().__init__(messages, **options)
        self._witness = allow_witness is True
        self.assertion = None
        self._single = False
        self._first_refuted = None

    @property
    def first_refuted(self):
        return deepcopy(self._first_refuted) if self.current is not None else None

    def next_assertion_input(self, history, *, compacted, max_added_bytes, compact_labels=False):
        """Use instead of other hints, once, for an isolated experiment only."""
        note = self._completed(
            history, compacted, lambda rows: _prepare(rows, max_added_bytes, compact_labels=compact_labels)
        )
        return note["messages"] if note else None

    def inspect_choices(self, response):
        self.assertion = None
        self._single = False
        super().inspect_choices(response)
        if self.active:
            try:
                self._single = len(response.choices) == 1
            except Exception:  # noqa: BLE001 - retain ordinary observation, never block the host
                self._single = False

    def choose(self, history, message, *, compacted, tools):
        expected = self._expected
        single, self._single = self._single, False
        self.assertion = None
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        if self.current is None:
            self._first_refuted = None
        elif single and self.latest["state"] == "tools":
            try:
                wire = dispatch_response._snapshot(message)[0]
                if cart_stream._digest([wire]) != expected:
                    return selected
                note = decision_assertion.check(
                    [*history, wire], compacted=compacted, allow_witness=self._witness
                )
                if note and note["turn"] == self.current["turn"]:
                    self.assertion = note
                    if note["state"] == "refuted" and self._first_refuted is None:
                        self._first_refuted = deepcopy(note)
            except Exception:  # noqa: BLE001 - no impact on ordinary review or selected response
                self.assertion = None
        return selected
