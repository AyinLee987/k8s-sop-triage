"""Read complete, visible Locust tables. Snapshots can overlap or repeat."""

from __future__ import annotations

import re

from triage.log_pages import (
    _counts,
    _page_inputs,
    _source,
    linked_output,
    reviewed_events,
)

_MULTI = "- Container(s): Multiple containers"
_BAR = "|".join("-" * n for n in (8, 76, 7, 13, 7, 7, 7, 7, 8, 11))
_PRODUCT = re.compile(r"/product/[0-9A-Z]{10}")
_INTEGER = re.compile(r"0|[1-9][0-9]*")
_RATE = re.compile(r"(?:0|[1-9][0-9]*)\.[0-9]{2}")
_FAILURES = re.compile(r"(0|[1-9][0-9]*)\([0-9]{1,3}\.[0-9]{2}%\)")


def _format(method, name, n, failed, avg, low, high, med, rate, errors):
    return (
        f"{method:<8} {name:<76} {n:>7} {failed:>12} | "
        f"{avg:>6} {low:>7} {high:>7} {med:>6} | {rate:>7} {errors:>11}"
    )


_HEADER = _format(
    "Type",
    "Name",
    "# reqs",
    "# fails",
    "Avg",
    "Min",
    "Max",
    "Med",
    "req/s",
    "failures/s",
)


def _row(text, number, *, total=False):
    if len(text) != len(_HEADER):
        return None
    fields = text.split()
    if total:
        fields.insert(0, "")
    if len(fields) != 12 or fields[4] != "|" or fields[9] != "|":
        return None
    method, name, count, failed, _, avg, low, high, med, _, rate, errors = fields
    if (
        _format(method, name, count, failed, avg, low, high, med, rate, errors) != text
        or not all(_INTEGER.fullmatch(v) for v in (count, avg, low, high, med))
        or not (match := _FAILURES.fullmatch(failed))
        or not _RATE.fullmatch(rate)
        or not _RATE.fullmatch(errors)
        or float(errors) > float(rate)
    ):
        return None
    n, failures = int(count), int(match[1])
    # Match Locust 2.33.2's fail_ratio * 100 at two-decimal boundaries.
    if n <= 0 or failures > n or failed != f"{failures}({failures / n * 100:.2f}%)":
        return None
    avg, low, high, med = map(int, (avg, low, high, med))
    if not (low <= avg <= high and low <= med <= high):
        return None
    return (method, name), {
        "line": number,
        "n": n,
        "failures": failures,
        "avg": avg,
        "min": low,
        "max": high,
        "med": med,
    }


def _table(block, first):
    # The pinned workload has fourteen distinct request series, including
    # nine products. Keep original positions, even on filtered pages.
    if len(block) != 18 or block[1] != _BAR or block[16] != _BAR:
        return None
    rows = {}
    for number, text in enumerate(block[2:16], first + 2):
        item = _row(text, number)
        if not item or item[0] in rows:
            return None
        rows[item[0]] = item[1]
    routes = list(rows)
    if (
        routes[:4]
        != [
            ("GET", "/"),
            ("GET", "/cart"),
            ("POST", "/cart"),
            ("POST", "/cart/checkout"),
        ]
        or routes[-1] != ("POST", "/setCurrency")
        or not all(m == "GET" and _PRODUCT.fullmatch(path) for m, path in routes[4:-1])
        or routes[4:-1] != sorted(routes[4:-1])
    ):
        return None
    aggregate = _row(block[17], first + 17, total=True)
    if not aggregate or aggregate[0] != ("", "Aggregated"):
        return None
    total = aggregate[1]
    # Each average is printed separately at whole-ms precision.
    if (
        sum(r["n"] for r in rows.values()) != total["n"]
        or sum(r["failures"] for r in rows.values()) != total["failures"]
        or min(r["min"] for r in rows.values()) != total["min"]
        or max(r["max"] for r in rows.values()) != total["max"]
        or abs(sum(r["n"] * (r["avg"] - total["avg"]) for r in rows.values()))
        >= total["n"]
    ):
        return None
    return {
        "first": first,
        "last": first + 17,
        "get": rows["GET", "/cart"],
        "post": rows["POST", "/cart"],
        "checkout": rows["POST", "/cart/checkout"],
        "total": total,
    }


def summaries(record, trace):
    """Return individual numerical observations, without inferring coverage or summing pages."""
    args = {}
    if not (events := reviewed_events(record, trace, args)):
        return []
    result = []
    for event, body, footer, tool, params, reply in _page_inputs(
        record, events, args, {"loadgenerator"}
    ):
        lines = footer.splitlines()
        if any(params.get(k) for k in ("container", "container_name")) or [
            s for s in lines if s.lower().startswith("- container")
        ] != [_MULTI]:
            continue
        # As in mixed_server_lines, verify the original envelope including
        # the declaration, then validate all remaining metadata unchanged.
        remaining = "\n".join(s for s in lines if s != _MULTI)
        if (
            not _counts(params, body, remaining)
            or not _source(remaining, params)
            or not linked_output(tool, params, reply, body + footer, "fetch_pod_logs")
        ):
            continue
        prefix = f"{params['pod_name']}/main: "
        # Never join lines around a missing row or another container.
        texts = [
            s[len(prefix) :] if s.startswith(prefix) else "" for s in body.splitlines()
        ]
        for index, text in enumerate(texts):
            if text == _HEADER and (
                table := _table(texts[index : index + 18], index + 1)
            ):
                result.append(
                    {
                        "call": event["call"],
                        "visible_from": event["visible_from"],
                        **table,
                    }
                )
    return result
