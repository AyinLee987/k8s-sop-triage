"""Self-contained GET /cart failure groups visible before an assistant answer.

Keep source identities and timestamps private. Do not bridge pages or
combine a precisely timed group with other failures on the same page.
"""

from __future__ import annotations

from triage import cart_request_review, cart_rpc_review, dispatch_review, tool_coach
from triage import visible_failures as vf
from triage.log_time import timestamp_ns

_SPAN = 2_000_000


def _segments(times):
    # Take an isolated set only. A chain 0,1,2,3 ms can be split in several
    # ways and is deliberately left unresolved, even for a requested count.
    group = []
    for stamp, key in sorted(times):
        if group and stamp - group[-1][0] > _SPAN:
            yield group
            group = []
        group.append((stamp, key))
    if group:
        yield group


def _groups(pages, facts, conflicts):
    if conflicts:
        # A malformed earlier row can disappear before a per-page lookup.
        # Do not form a smaller group from the survivors.
        return None
    found = {}
    first = {}
    ambiguous = set()
    for pos, page, counts in pages:
        keys = {kinds[vf._DONE]: key for key, kinds in page.items() if vf._DONE in kinds}
        relevant = {}
        for obs in vf._observations(page, facts, conflicts):
            if (obs.method, obs.path, obs.status) == ("GET", "/cart", 500):
                relevant[keys[obs.completion_line]] = obs
        times = []
        for key in keys.values():
            row = facts[key, vf._DONE]
            if (row.get("http.req.method"), row.get("http.req.path"), str(row.get("http.resp.status"))) != (
                "GET",
                "/cart",
                "500",
            ):
                continue
            if key not in relevant:
                # Status alone is insufficient to validate a completion.
                return None
            times.append((timestamp_ns(row["timestamp"]), key))
        for segment in _segments(times):
            size = len(segment)
            if size < 3:
                continue
            members = frozenset(key for _, key in segment)
            if members in found:
                continue
            span = segment[-1][0] - segment[0][0]
            if span > _SPAN:
                ambiguous.update(members)
                continue
            for key in members:
                if first.setdefault(key, members) != members:
                    ambiguous.add(key)
            found[members] = {
                **pos,
                "count": size,
                "span_ms": (span + 999_999) // 1_000_000,
                "shown": counts["shown"],
                "omitted": counts["available"] - counts["shown"],
                "completion_lines": sorted(relevant[k].completion_line for _, k in segment),
                "groups": cart_rpc_review._groups(relevant[k] for _, k in segment),
            }
    return [row for members, row in found.items() if members.isdisjoint(ambiguous)]


def review(messages):
    """Call on the history just before the pending answer. Never use a result archive."""
    try:
        if not isinstance(messages, (list, tuple)) or not messages or messages[-1].get("role") != "tool":
            return None
        dispatch_review._inventory([*messages, {"role": "assistant"}])
        arrivals = tool_coach._arrivals(messages, latest_only=False)
        pages, facts, conflicts = cart_request_review._read_pages(arrivals)
        bursts = _groups(pages, facts, conflicts)
        if bursts is not None:
            return {"version": 1, "verified_frontend_pages": len(pages), "bursts": bursts}
    except cart_request_review._INVALID:
        pass
    return None
