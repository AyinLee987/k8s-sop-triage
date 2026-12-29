"""Optional timing for unrecognized fields in the frozen, local oncall study.

The public projection and assessment remain authoritative. The additional
record contains only ordinals and booleans, never argument values or hashes.
It cannot establish what the model read or how it interpreted a reply.
"""

from __future__ import annotations

import json
from itertools import combinations

from scripts import incident_events as events


def require(condition):
    if not condition:
        raise ValueError("unbound event sequence")


def _encode(value):
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def _map(raw, receipts):
    """Assign transient labels to every request on both sides, not just rejected ones."""
    require(type(raw) is bytes and type(receipts) is list and receipts)
    table = {}

    def alias(tool, arguments):
        require(tool in events._KEYS and type(arguments) is dict)
        token = table.setdefault((tool, _encode(arguments)), str(len(table)))
        return {"command" if tool == "inspect" else "text": token}

    canonical = []
    for n, row in enumerate(receipts, 1):
        require(
            type(row["issued"]) is int
            and n == row["issued"]
            and type(row["ok"]) is bool
        )
        args, tool = row["arguments"], row["tool"]
        masked = alias(tool, args)
        extra = not args.keys() <= events._KEYS[tool]
        require(not extra or (tool == "inspect" and not row["ok"]))
        canonical.append(
            {
                "tool": tool,
                "arguments": masked,
                "ok": row["ok"],
                "sha256": row["sha256"],
                "extra": extra,
            }
        )

    def lines():
        for line in raw.splitlines():
            if not line.strip():
                continue
            ev = json.loads(line, object_pairs_hook=events._unique)
            require(type(ev) is dict)
            item = ev.get("item", {})
            require(type(item) is dict)
            if item.get("type") == "mcp_tool_call":
                require(item.get("server") == "oncall")
                item["arguments"] = alias(item["tool"], item["arguments"])
                if ev["type"] == "item.completed":
                    flags = item["result"]
                    if "isError" in flags and "is_error" in flags:
                        require(flags["isError"] is flags["is_error"])
            yield _encode(ev).encode("ascii")

    record = events.compact(b"\n".join(lines()))
    require(not record["issues"] and not events.verify(record, canonical))
    calls = record["calls"]
    by_key = {events._signature(c): c for c in calls}
    require(len(by_key) == len(calls))
    output = []
    for n, row in enumerate(canonical, 1):
        call = by_key[events._signature(row)]
        output.append(
            {
                "issued": n,
                "batch": call["batch"],
                "start": call["start"],
                "end": call["end"],
                "extra": row["extra"],
                "ok": row["ok"],
            }
        )
    require(
        sorted(k for c in output for k in (c["start"], c["end"]))
        == list(range(1, 2 * len(output) + 1))
    )
    return output


def project(raw: bytes, receipts: list[dict]) -> list[dict] | None:
    """Take the raw stream and already replayed server receipts or abstain."""
    try:
        return _map(raw, receipts)
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        return None


def counts(positions):
    """For rejected extra fields only, count overlaps and subsequent starts."""
    require(type(positions) is list and positions)
    bad = [r for r in positions if r["extra"] is True and r["ok"] is False]
    if not bad:
        return (0, 0)
    first = min(r["end"] for r in bad)
    return (
        sum(
            max(a["start"], b["start"]) < min(a["end"], b["end"])
            for a, b in combinations(bad, 2)
        ),
        sum(r["start"] > first for r in bad),
    )
