"""R292. Bind the name screen to exact array items and count its review cost."""

from __future__ import annotations

import json
from collections import Counter

from scripts import exclusion_names
from triage import holmes_io


def _spans(text):
    """Walk only a decision already validated by inspect, without reserializing."""
    decoder = json.JSONDecoder()
    fence = holmes_io.json_fence(text.strip())

    def skip(pos):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        return pos

    def after(pos, token):
        pos = skip(pos)
        if not text.startswith(token, pos):
            raise ValueError("unexpected decision layout")
        return skip(pos + 1)

    # diagnosis_block detects the fence on the stripped answer. Walk the
    # original so all positions include whitespace and the unmodified prose.
    pos = skip(0) + (fence.body_start if fence else 0)
    pos = after(pos, "{")
    while text[pos] != "}":
        key, end = decoder.raw_decode(text, pos)
        pos = after(end, ":")
        if key == "not_causes":
            pos = after(pos, "[")
            while text[pos] != "]":
                _, end = decoder.raw_decode(text, pos)
                yield [pos, end]
                pos = skip(end)
                if text[pos] != "]":
                    pos = after(pos, ",")
            return
        _, end = decoder.raw_decode(text, pos)
        pos = skip(end)
        if text[pos] != "}":
            pos = after(pos, ",")


def project(text):
    """Add half-open character offsets in the full report to every exclusion."""
    report = exclusion_names.inspect(text)
    if report["rows"]:
        for row, span in zip(report["rows"], _spans(text), strict=True):
            row["span"] = span
    return report


def summary(reports):
    """Count repeated mentions in different rows and unique report/service pairs."""
    arms = {}
    for arm in "ABC":
        mentions = [
            [name for row in report["rows"] for name in row[arm]]
            for report in reports.values()
        ]
        arms[arm] = {
            "reports": sum(bool(names) for names in mentions),
            "rows": sum(
                bool(row[arm]) for report in reports.values() for row in report["rows"]
            ),
            "mentions": sum(len(names) for names in mentions),
            "pairs": sum(len(set(names)) for names in mentions),
        }
    return {
        "n": len(reports),
        "status": dict(Counter(r["status"] for r in reports.values())),
        "entries": sum(len(r["rows"]) for r in reports.values()),
        "unnamed": sum(not row["A"] for r in reports.values() for row in r["rows"]),
        "arms": arms,
    }


def match(report, service, spans):
    """Separate naming the same service anywhere from pointing to its cited row."""
    spans = list(spans)
    for interval in spans:
        if (
            not isinstance(interval, (list, tuple))
            or len(interval) != 2
            or not all(type(x) is int for x in interval)
            or not 0 <= interval[0] < interval[1]
        ):
            raise ValueError("invalid quotation interval")
    result = {}
    for arm in "ABC":
        rows = [row for row in report["rows"] if service in row[arm]]
        result[arm] = {
            "rows": [row["index"] for row in rows],
            "overlap": [
                row["index"]
                for row in rows
                if any(a < row["span"][1] and row["span"][0] < b for a, b in spans)
            ],
        }
    return result
