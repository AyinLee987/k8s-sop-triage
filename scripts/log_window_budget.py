"""Size estimates only. Never fabricate observations or run historical tool calls."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import NamedTuple

from scripts import log_window_opportunities as audit
from triage import drift_prompt, log_window_capture
from triage.redecision import require

_CAP = 1024
_RISK = ("disjoint", "short_tail")


class Size(NamedTuple):
    kind: str
    empty: bool
    low: int
    high: int
    read_high: int


def _size(turn, number, window, *, empty, outside):
    """Price only placeholder text. Unknown row counts can change the length by a few digits."""
    a, b = (x - y for x, y in zip(window.effective, window.requested, strict=True))
    prefix = f"\n\n{drift_prompt._WINDOW_GUIDE}第 {turn} 轮 #{number}。"

    def cost(maximal, failed=False):
        info = {"start_shift_ms": a, "end_shift_ms": b, "previous": "failed" if failed else "read"}
        if empty:
            require(type(outside) is int and outside > 0)
            info["requested_hits"] = outside if b < 0 and maximal else 0
        return len((prefix + log_window_capture.describe(info)).encode("utf8"))

    return Size(audit.shape(window), empty, cost(False), cost(True, True), cost(True))


def _prior(history, turn, counts):
    ready = drift_prompt._prepare(history, _CAP, verified=True, log_display_guide=True)
    counts["batches"] += 1
    if not ready:
        return 0
    require(ready["through_turn"] == turn)
    total = 0
    for row, updated in zip(history, ready["messages"], strict=True):
        if row == updated:
            continue
        require(row["role"] == "tool" and updated["content"].startswith(row["content"]))
        suffix = updated["content"][len(row["content"]) :]
        counts["notices"] += suffix.count(drift_prompt._VERIFIED)
        counts["display"] += suffix.count(drift_prompt._COUNT_GUIDE)
        total += len(suffix.encode("utf8"))
    require(0 < total <= _CAP)
    return total


def _capacity(items, prior, totals):
    if not items:
        return
    low, high = (prior + sum(getattr(item, attr) for item in items) for attr in ("low", "high"))
    read_high = prior + sum(item.read_high for item in items)
    require(0 <= prior <= low <= read_high <= high)
    status = "too_long" if low > _CAP else "fits" if high <= _CAP else "uncertain"
    risks = [s for s in items if s.kind in _RISK]
    totals["candidates"] += len(items)
    totals["batches"] += 1
    totals["risk"] += len(risks)
    totals["risk_batches"] += bool(risks)
    totals["time_empty_risk"] += sum(s.empty for s in risks)
    totals["all_" + status] += len(items)
    if risks:
        totals["risk_max_bytes"] = max(totals["risk_max_bytes"], high)
        totals["risk_max_if_previous_read"] = max(totals["risk_max_if_previous_read"], read_high)
        totals["risk_with_prior"] += len(risks) if prior else 0
        totals["risk_" + status] += len(risks)
        totals["time_empty_risk_" + status] += sum(s.empty for s in risks)
        totals["risk_batches_" + status] += 1


def run():
    counts, full, scope = Counter(), Counter(), Counter()
    for _, history, archive in audit.redecision.histories():
        counts["runs"] += 1
        starts = [i for i, r in enumerate(history) if r["role"] == "assistant"]
        n, issued = drift_prompt._checked_history(history[:-1])
        require(starts[-1] == len(history) - 1 and n + 1 == len(starts))
        by_turn = defaultdict(list)
        for turn, kind, reason, slot, window, outside in audit.details(history, archive):
            if reason not in ("displayed_candidate", "empty_after_time"):
                continue
            number = issued[archive[slot - 1]["tool_call_id"]]
            item = _size(turn, number, window, empty=reason == "empty_after_time", outside=outside)
            require(item.kind == kind and 1 <= turn <= n)
            by_turn[turn].append(item)
        for turn, end in enumerate(starts[1:], 1):
            prior = _prior(history[:end], turn, counts)
            items = by_turn[turn]
            _capacity(items, prior, full)
            _capacity([v for v in items if v.kind != "whole_seconds"], prior, scope)
    require((counts["runs"], counts["batches"], counts["notices"], counts["display"]) == (24, 451, 40, 8))
    require((full["candidates"], scope["candidates"]) == (97, 22))
    for group in (full, scope):
        require((group["risk"], group["risk_batches"], group["time_empty_risk"]) == (20, 12, 12))
    return {"baseline": counts, "all": full, "fractional": scope}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - never disclose a private prefix
        raise SystemExit("Unable to verify window capacity.") from None
