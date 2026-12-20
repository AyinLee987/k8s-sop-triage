"""Visible same-page repetition in frozen Holmes logs, not evidence of reader identity.

Compare complete displayed lines, including any container prefix. Never compare
lines across pages. Even counts and consecutive pairs are independent screens,
not requirements for the --previous and default reads to overlap. A filtered
subset preserves the original displayed positions when checking adjacency.

Run with python -B -I -S -X utf8 tests/log_source_overlap_replay.py.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import pairwise
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_selection_replay as selection

from triage import cart_write_repair, log_preview, log_severity
from triage.redecision import require


def _stats(rows):
    """Rows carry original zero-based page positions and exact displayed strings."""
    counts = Counter(line for _, line in rows)
    repeats = [n for n in counts.values() if n > 1]

    def paired(a, b):
        return b[0] == a[0] + 1 and a[1] == b[1]

    even = len(rows) >= 2 and all(n % 2 == 0 for n in counts.values())
    adjacent = even and all(paired(a, b) for a, b in zip(rows[::2], rows[1::2], strict=True))
    return Counter(
        pages=int(bool(rows)),
        rows=len(rows),
        eligible_pages=int(len(rows) >= 2),
        repeated_pages=int(bool(repeats)),
        repeated_rows=sum(repeats),
        excess_rows=sum(n - 1 for n in repeats),
        disjoint_pairs=sum(n // 2 for n in repeats),
        all_even_pages=int(even),
        all_adjacent_pages=int(adjacent),
        any_adjacent_pages=int(any(paired(a, b) for a, b in pairwise(rows))),
    )


def _cart(text, pod):
    # No assumptions about the requested interval or identity of a business request.
    if len(text) > log_severity._MAX_LINE:
        return False
    try:
        return cart_write_repair._recognized(text, pod)
    except (ValueError, OverflowError, RecursionError):
        return False


def _page(row, call):
    # Validate archived payload, body boundaries, label grammar and shown count.
    content = selection._lines(row, call)
    result = call["result"]
    params = result["params"]
    body, _ = log_preview.split_output(result["data"])
    raw = list(enumerate(body.splitlines()))
    full = _stats(raw)
    full["blank_content_rows"] = sum(not text.strip() for text in content)
    selected = []
    if row["service"] == "frontend" and params["namespace"] == "boutique":
        pod = params["pod_name"]
        for item, text in zip(raw, content, strict=True):
            if row["multiple_containers"] and not item[1].startswith(pod + "/server: "):
                continue
            if _cart(text, pod):
                selected.append(item)
    return full, _stats(selected)


def run():
    audit = selection.peers.audit
    groups = (
        (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        audit.archive._records(),
    )
    visible, cart = ({k: Counter() for k in ("all", "displayed", "omitted")} for _ in range(2))
    counts = Counter()
    states = Counter()
    for records in groups:
        for messages, calls in records:
            pages = selection.peers.handoff._trace(messages, calls)
            counts.update(traces=1, calls=len(pages))
            for row in pages:
                state = row["state"]
                require(state in ("displayed", "omitted", "empty", "unverified", "error"))
                states[state] += 1
                if not row.get("shown"):
                    continue
                require(state in ("displayed", "omitted"))
                full, targets = _page(row, calls[row["call"] - 1])
                for key in (state, "all"):
                    visible[key].update(full)
                    cart[key].update(targets)
    require(counts == {"traces": 63, "calls": 1387})
    require(visible["all"]["pages"] == 1036 and visible["all"]["rows"] == 37559)
    return {
        "visible_only": True,
        "reader_overlap_identifiable": False,
        "archive": counts,
        "states": states,
        "displayed_lines": visible,
        "frontend_post_cart": cart,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - archive errors may include private lines
        sys.exit("Could not verify the frozen display records.")
