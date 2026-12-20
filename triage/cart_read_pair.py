"""Private, two-turn evidence check on verified cart log calls in a single investigation.

Use a separate context per investigation. Dispatch explicitly selected consecutive calls,
and accept each after appending its unmodified message. No search for a previous request.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from hashlib import blake2b
from secrets import token_bytes
from threading import Lock

from triage import (
    dispatch_review,
    drift_prompt,
    log_delivery,
    log_window_batch,
    log_window_delta,
)


def _require(ok):
    if not ok:
        raise ValueError("unverified cart follow-up")


class _Page:
    __slots__ = ("inputs", "scope", "visible", "window")

    def __init__(self, key, logs, params, targets, shown, first):
        self.scope = blake2b(
            (params["namespace"] + "\0" + params["pod_name"]).encode(), key=key, digest_size=32
        ).digest()
        self.window = log_window_delta.requested(params)
        _require(self.window is not None)
        if first is not None:
            _require(
                first.scope == self.scope
                and self.window[0] <= first.window[0]
                and first.window[1] <= self.window[1]
            )
            self.window = first.window
        self.inputs = Counter()
        self.visible = Counter()
        selected = set(shown)
        for i in targets:
            row = logs[i]
            if self.window[0] <= row.timestamp_ms <= self.window[1]:
                # Retain neither original strings nor per-row clocks. Exact content
                # equivalence, not proof of physical event identity.
                token = blake2b(
                    row.timestamp_ms.to_bytes(8, "big") + row.content.encode("utf8"), key=key, digest_size=32
                ).digest()
                self.inputs[token] += 1
                if i in selected:
                    self.visible[token] += 1


def _coverage(first, second):
    # For each indistinguishable class take the maximum, never the sum.
    # Compute against the initial set even if later rows fill the display.
    a = first.inputs
    verified = a & (first.visible | second.visible)
    shortfall = a - verified
    hidden = shortfall & (second.inputs - verified)
    result = {
        "targets": a.total(),
        "initial": first.visible.total(),
        "gained": verified.total() - first.visible.total(),
        "not_shown": hidden.total(),
        "not_matched": (shortfall - hidden).total(),
        "additional_shown": (second.visible - a).total(),
    }
    _require(result["targets"] == sum(result[k] for k in ("initial", "gained", "not_shown", "not_matched")))
    return result


def _confirm(history, call, ticket):
    turn, issued = drift_prompt._checked_history(history)
    draft, message = history[-2:]
    _require(draft["role"] == "assistant" and message["role"] == "tool")
    (item,) = draft["tool_calls"]
    key = item["id"]
    _require(key == message["tool_call_id"])
    fn = item["function"]
    _require(ticket._request_digest == log_delivery._hash([key, fn["name"], fn["arguments"]]))
    req = ticket._request()
    _require(req is not None)
    note = ticket.visible(req, call, log_window_batch._bare(message))
    _require(note and note["check"] == "cart_completions")
    return {"turn": turn, "issued": issued[key], "current": note["current"], "previous": note["previous"]}


def _notice(info):
    a, b = info["first"], info["second"]
    lines = [
        f"首查 #{a['issued']}，补查 #{b['issued']}。只核对首查请求时段内已读到的加购完成日志（含失败）。"
    ]
    for label, read in (("首查", a), ("补查", b)):
        for key, name in (("current", "当前"), ("previous", "前一")):
            if read[key] == "failed":
                lines.append(f"{label}{name}容器读取失败。")
    if info["targets"]:
        lines.append(
            f"首批识别 {info['targets']} 行，原页展示 {info['initial']} 行，补页新增核实 {info['gained']} 行。"
        )
        if info["not_shown"]:
            lines.append(f"补查仍读到但未展示 {info['not_shown']} 行，可核对筛选、时段和展示上限。")
        if info["not_matched"]:
            lines.append(f"补查缺少 {info['not_matched']} 行匹配，原因未定，需另查原时段留存。")
        if info["additional_shown"]:
            lines.append(f"原时段内补页另有 {info['additional_shown']} 行超出首批份数。")
        lines.append("按容器毫秒和整行核对，重复展示不累加。只给份数，不能据此把补页的某个状态码归给首批。")
    else:
        lines.append("首批已读内容未识别到目标，不能推断没有请求。")
    lines.append("不保证日志完整。")
    return "\n\n" + drift_prompt._CART_FOLLOWUP + "".join(lines)


def _capture(slot, logs, params, targets, shown):
    if type(slot) is tuple and len(slot) == 2 and type(slot[0]) is Followup:
        Followup._collect(slot[0], slot[1], logs, params, targets, shown)


class Followup:
    """One owner, two calls. Unsupported, conflicting or concurrent use disables comparison only."""

    __slots__ = (
        "_bound",
        "_first",
        "_history",
        "_key",
        "_lock",
        "_pending",
        "_prefix",
        "_receipt",
        "_state",
        "_ticket",
        "_token",
    )

    def __init__(self):
        self._lock = Lock()
        self._state = "new"
        self._clear()

    def _clear(self):
        self._history = self._bound = self._token = None
        self._key = self._ticket = self._pending = self._first = self._receipt = self._prefix = None

    def __getstate__(self):
        raise TypeError("local cart observations cannot be serialized")

    def __enter__(self):
        with self._lock:
            _require(self._state == "new")
            self._key = token_bytes(32)
            self._state = "ready"
        return self

    def _stop(self):
        self._clear()
        self._state = "closed"

    def close(self):
        with self._lock:
            self._stop()

    def __exit__(self, *args):
        self.close()

    def _collect(self, token, logs, params, targets, shown):
        with self._lock:
            if self._state != "reading" or token is not self._token:
                return
            try:
                _require(self._pending is None)
                self._pending = _Page(self._key, logs, params, targets, shown, self._first)
            except Exception:  # noqa: BLE001 - never discard the independent tool diagnostic
                self._stop()

    def _start(self, history, request):
        _require(self._state == "ready" and type(history) is list)
        dispatch_review._inventory(history)
        (item,) = history[-1]["tool_calls"]
        fn = item["function"]
        _require(
            log_delivery._read(request)[0] == log_delivery._hash([item["id"], fn["name"], fn["arguments"]])
        )
        if self._first is None:
            # Hold the host list (no copy) until close, since Python may reuse object ids.
            self._history = history
        else:
            length, prior = self._prefix
            _require(history is self._history and len(history) == length + 1)
            _require(prior == log_window_batch._prefix(history[:length]))
        self._bound = (len(history), log_window_batch._prefix(history))
        self._state = "reading"
        self._token = object()
        return self, self._token

    def dispatch(self, history, invoke, request, *args, **kwargs):
        """Call exactly once after the host appends the pending assistant draft."""
        with self._lock:
            try:
                slot = self._start(history, request)
            except Exception:  # noqa: BLE001 - mismatched drafts still run normally
                self._stop()
                slot = None
        if slot is None:
            return log_delivery.dispatch(invoke, request, *args, **kwargs)
        try:
            call, ticket = log_delivery._dispatch(False, None, invoke, request, args, kwargs, cart_rows=slot)
        except BaseException:
            self.close()
            raise
        with self._lock:
            if self._state == "reading" and self._pending is not None and ticket:
                self._token = None
                self._ticket = ticket
                self._state = "waiting"
            else:
                self._stop()
        return call, ticket

    def accept(self, history, call, ticket, *, compacted):
        """Return an aggregate only on the second receipt. Leave tools and history untouched."""
        with self._lock:
            keep = False
            try:
                _require(compacted is False and self._state == "waiting" and self._ticket is ticket)
                length, before = self._bound
                _require(history is self._history and len(history) == length + 1)
                _require(before == log_window_batch._prefix(history[:length]))
                receipt = _confirm(history, call, ticket)
                if self._first is None:
                    self._prefix = (len(history), log_window_batch._prefix(history))
                    self._first, self._receipt = self._pending, receipt
                    self._bound = self._pending = self._ticket = None
                    self._state = "ready"
                    keep = True
                    return None
                _require(
                    receipt["turn"] == self._receipt["turn"] + 1
                    and receipt["issued"] == self._receipt["issued"] + 1
                )
                return {"first": self._receipt, "second": receipt, **_coverage(self._first, self._pending)}
            except Exception:  # noqa: BLE001 - a missing diagnostic cannot affect the host
                return None
            finally:
                if not keep:
                    self._stop()

    def input(self, history, call, ticket, *, compacted, max_added_bytes=1024):
        """Consume the second receipt just before one completion, or keep the host input."""
        try:
            info = self.accept(history, call, ticket, compacted=compacted)
            _require(info and type(max_added_bytes) is int and 0 < max_added_bytes <= 1024)
            suffix = _notice(info)
            _require(len(suffix.encode("utf8")) <= max_added_bytes)
            result = deepcopy(history)
            result[-1]["content"] += suffix
            result[-1].pop("token_count", None)
            return result
        except Exception:  # noqa: BLE001 - a diagnostic must not interrupt the stream
            return history
        finally:
            self.close()
