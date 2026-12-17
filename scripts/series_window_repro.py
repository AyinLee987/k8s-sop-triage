"""Measure time-only payment log retries on fixed synthetic inputs with pinned Holmes.

No archived queries or records. Both clocks agree by construction. Compare
the displayed response to the known input rows, never infer order identity.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import log_retained_repro as retained
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import (
    holmes_io,
    log_pages,
    series_followup,
    service_log_followup,
    tool_evidence,
)
from triage.log_preview import split_output
from triage.log_time import timestamp_ns

_PAY = "paymentservice-synthetic"
_CHECKOUT = "checkoutservice-synthetic"
_START, _END = 120_000, 360_000
_AT = int(pinned.BASE.timestamp()) * 1000
_NOW = pinned.BASE + timedelta(minutes=7)
_REQUIRE = retained._require


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return _NOW.astimezone(tz)


def _params(pod, start, end, limit):
    return {
        "namespace": "boutique",
        "pod_name": pod,
        "start_time": pinned._at(start),
        "end_time": pinned._at(end),
        "filter": None,
        "exclude_filter": None,
        "limit": limit,
    }


def _wire(pod, ms, entry):
    return f"[{pod}/server] {pinned._at(ms)} " + json.dumps(entry, sort_keys=True)


def _payment_line(ms, kind):
    component, message = {
        "C": ("server", "PaymentService#Charge invoked with request synthetic"),
        "N": ("server", "background event"),
        "T": ("charge", "Transaction processed: synthetic"),
    }[kind]
    row = {
        "severity": "info",
        "name": "paymentservice-" + component,
        "hostname": _PAY,
        "pid": 3,
        "message": message,
        "time": _AT + ms,
    }
    return _wire(_PAY, ms, row)


def _payment(kinds):
    # One earlier real entry, and a separate one exactly at the inclusive
    # tool endpoint. Neither is inside the report's half-open interval.
    _REQUIRE(0 < len(kinds) < 200)
    return "\n".join(
        [
            _payment_line(20_000, "C"),
            *(_payment_line(_START + 1000 * i, k) for i, k in enumerate(kinds, 1)),
            _payment_line(_END, "C"),
        ]
    )


def _checkout(api):
    messages = ('[PlaceOrder] user_id="synthetic"', "payment went through (synthetic)")
    wire = []
    for i, m in enumerate(messages):
        ms = _START + 1500 + i * 500
        wire.append(_wire(_CHECKOUT, ms, {"timestamp": pinned._at(ms), "message": m, "severity": "info"}))
    args = _params(_CHECKOUT, _START, _END, 40)
    args["filter"] = "PlaceOrder|payment"
    return stages.render_wire(api, args, "\n".join(wire), clock=_Clock)


def _pending():
    claim = {
        "object": "boutique/Deployment/checkoutservice",
        "mechanism": "network",
        "cause": "延迟 138–224ms",
        "explains": "实测中位 173ms",
        "confidence": 0.7,
        "evidence": [
            "00:02–00:05 的 7 单，最后一次下游响应→payment 开始处理 为 138/144/157/173/188/201/224 ms"
        ],
    }
    return {"role": "assistant", "content": json.dumps({"root_causes": [claim], "explanation": "synthetic"})}


def _history(*pages):
    history = [{"role": "user", "content": "synthetic"}]
    for i, (args, status, text) in enumerate(pages):
        _REQUIRE(status == "success")
        name = "fetch_pod_logs"
        cid = f"synthetic-{i}"
        encoded = json.dumps(args)
        request = {"id": cid, "function": {"name": name, "arguments": encoded}}
        metadata = json.dumps({"tool_call_id": cid, "tool_name": name})
        content = tool_evidence._ECHO + encoded + tool_evidence._END + tool_evidence._META + metadata + text
        history.append({"role": "assistant", "tool_calls": [request]})
        history.append({"role": "tool", "tool_call_id": cid, "name": name, "content": content})
    return history


def _measure(page):
    """Count only displayed, strictly recognized application entries."""
    args, status, text = page
    _REQUIRE(status == "success" and args["pod_name"] == _PAY)
    body, footer = split_output(text)
    counts = log_pages._counts(args, body, footer)
    bounds = log_pages._time_bounds(args, footer, True)
    _REQUIRE(
        counts and bounds and bounds[:2] == tuple(timestamp_ns(args[k]) for k in ("start_time", "end_time"))
    )
    where = Counter(inside=0, endpoint=0, earlier=0)
    for line in body.splitlines():
        row = holmes_io.parse_object(line)
        if service_log_followup._marker("paymentservice", row, _PAY) != "charge_invoked":
            continue
        ms = row["time"] - _AT
        _REQUIRE(ms <= _END)
        where["earlier" if ms < _START else "endpoint" if ms == _END else "inside"] += 1
    return dict(where, shown=counts[1], omitted=counts[3])


def _case(api, checkout, kinds, limit):
    wire = _payment(kinds)
    original = _params(_PAY, 0, 60_000, limit)
    earlier = stages.render_wire(api, original, wire, clock=_Clock)
    _REQUIRE(_measure(earlier) == {"earlier": 1, "inside": 0, "endpoint": 0, "shown": 1, "omitted": 0})
    advice = series_followup.preview(_history(earlier, checkout), _pending())
    _REQUIRE(advice and advice.params == _params(_PAY, _START, _END, limit))
    candidate = stages.render_wire(api, advice.params, wire, clock=_Clock)
    seen = _measure(candidate)
    # Cross-check the actual fetch against one retained batch and a larger
    # display cap. Identify rows by position, independently of the marker parser.
    full = len(kinds) + 1
    data = retained.capture(
        api,
        wire,
        pod=_PAY,
        start_time=advice.params["start_time"],
        end_time=advice.params["end_time"],
        limit=limit,
        expanded_limit=full + 1,
        now=_NOW,
    )
    expected = tuple(range(2, full + 2))
    _REQUIRE(
        data["first"] == candidate
        and data["expanded_rows"] == expected
        and data["initial_rows"] == expected[-limit:]
    )
    visible = sum(kinds[i - 2] == "C" for i in expected[-limit:] if i != full + 1)
    _REQUIRE(seen == {"inside": visible, "earlier": 0, "endpoint": 1, "shown": limit, "omitted": full - limit})
    truth = kinds.count("C")
    expanded = _measure(data["expanded"])
    _REQUIRE(expanded == {"inside": truth, "earlier": 0, "endpoint": 1, "shown": full, "omitted": 0})
    return earlier, candidate, (truth, visible)


def _group(api, checkout, cases, limit):
    baseline = set()
    by_reply = {}
    counts = Counter()
    for kinds in cases:
        earlier, candidate, (truth, visible) = _case(api, checkout, kinds, limit)
        baseline.add(earlier[2])
        by_reply.setdefault(candidate[2], set()).add(bool(truth))
        counts.update(
            batches=1,
            with_entry=int(bool(truth)),
            visible=int(bool(visible)),
            hidden_all=int(bool(truth and not visible)),
            hidden_some=int(0 < visible < truth),
            source_entries=truth,
            displayed_entries=visible,
        )
    _REQUIRE(len(baseline) == 1)
    return dict(
        counts,
        limit=limit,
        distinct_replies=len(by_reply),
        ambiguous_replies=sum(len(outcomes) > 1 for outcomes in by_reply.values()),
    )


def reproduce(source):
    api = pinned._load(source)
    checkout = _checkout(api)
    small = ["".join(bits[:3]) + "T" + "".join(bits[3:]) for bits in product("NC", repeat=5)]
    large = ["N" * 81, "CC" + "N" * 79, "N" * 79 + "CC"]
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "small": [_group(api, checkout, small, limit) for limit in range(1, 8)],
        "eighty": _group(api, checkout, large, 80),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True, help="Local pinned Holmes source tree")
    args = parser.parse_args(argv)
    try:
        result = reproduce(args.source)
    except (ValueError, OSError, ImportError, TypeError, KeyError):
        parser.exit(2, "Could not verify the synthetic payment window experiment.\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
