"""Check the full secondary-claim preview against four-order interventions, never historical logs."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from types import SimpleNamespace

from scripts import scope_sensitivity
from scripts.trajectory_review import write
from triage import latency_edit, refusal_review, remediate, symptom_scope, wording
from triage.holmes_io import read_response

from . import refusal_analysis as lab


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic scope experiment")


def _at(ms):
    clock = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)
    return clock.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _pages(durations):
    """A synthetic clock and identifiers. Only the four HTTP durations come from the lab."""
    done = []
    for i, ms in enumerate(durations):
        item = {
            "http.req.id": f"synthetic-{i}",
            "session": f"demo-{i}",
            "http.req.method": "POST",
            "http.req.path": "/cart/checkout",
            "timestamp": _at(ms),
            "message": "request complete",
            "http.resp.status": 200 if i else 500,
            "http.resp.took_ms": ms,
        }
        done.append(item)
    error = {
        **done[0],
        "message": "request error",
        "timestamp": _at(durations[0] - 1),
        "error": "rpc Code(400) cannot process visa_electron credit cards. Only VISA or MasterCard is accepted.",
    }
    del error["http.resp.status"]
    del error["http.resp.took_ms"]
    return [
        ('request error|"http.resp.status": 500', [error, done[0]]),
        ('"http.resp.status": 200', sorted(done[1:], key=lambda x: x["timestamp"])),
    ]


def _monitor(pages, ordered, template):
    _require(template in ("legacy", "arithmetic", "current"))
    lines = [r for _, rows in pages for r in rows]
    body = "\n".join(json.dumps(row) for row in sorted(lines, key=lambda r: r["timestamp"]))
    local = SimpleNamespace(_run=lambda *_: SimpleNamespace(ok=True, stdout=body))
    metrics = remediate.observe(local, "2026-01-01T00:00:00Z", 15, 15, sleep=lambda _: None)
    _require(not metrics.get("observation_error") and metrics["requests"] == metrics["checkout_attempts"] == 4)
    _require(metrics["checkout_failed"] == metrics["http_500"] == metrics["card_rejected"] == 1)
    _require(metrics["checkout_p50_ms"] == median(ordered) and metrics["p50_ms"] == ordered[2])
    if template != "current":
        metrics.pop("summary_revision")
    if template == "legacy":
        metrics["checkout_p50_ms"] = ordered[2]
    return remediate.describe(metrics, checkout=True)


def transcript(base, *, template="legacy"):
    """Generate two receipt-aligned log responses without forwarding a benchmark probe or arm ID."""
    _require(set(base) == {"rejected_ms", "ok_ms"} and len(base["ok_ms"]) == 3)
    durations = [base["rejected_ms"], *base["ok_ms"]]
    _require(all(type(ms) is int and lab.LATE <= ms < 1000 for ms in durations))
    pages = _pages(durations)
    prompt = (
        "用户反馈：下单变慢，没有报错。\n" + symptom_scope.MARKER + _monitor(pages, sorted(durations), template)
    )
    messages, calls = [{"role": "user", "content": prompt}], []
    for i, (pattern, rows) in enumerate(pages):
        tool = "fetch_pod_logs"
        params = {"namespace": "boutique", "pod_name": "frontend-demo", "filter": pattern}
        req = {"id": str(i), "function": {"name": tool, "arguments": json.dumps(params)}}
        data = "\n".join(json.dumps(row) for row in rows)
        messages.append({"role": "assistant", "tool_calls": [req]})
        messages.append({"role": "tool", "tool_call_id": str(i), "name": tool, "content": data})
        calls.append({"tool_name": tool, "tool_call_id": str(i), "result": {"status": "success", "data": data}})
    claims = [
        {"object": "checkoutservice", "role": "primary"},
        {
            "object": "paymentservice",
            "role": "secondary",
            "cause": "支付拒收 visa_electron 卡种",
            "explains": "解释 1 个 HTTP 500。对下单延迟贡献为 0%",
        },
    ]
    answer = json.dumps({"root_causes": claims}, ensure_ascii=False)
    messages.append({"role": "assistant", "content": answer})
    return {"messages": messages, "tool_calls": calls, "result": answer}


def _choice(base, *, template="legacy"):
    choice = scope_sensitivity.select(transcript(base, template=template))
    _require(choice["shape"] == choice["secondary"] == [2])
    return bool(choice["trial"])


def _available(base):
    raw = transcript(base, template="current")
    trace = wording.review(raw)
    scope = symptom_scope.inspect(raw, trace, latency_edit.evidence(raw, trace["events"]))
    observed = latency_edit.failure_timing.inspect(raw, trace, scope)
    return bool(observed and observed["draft"]), bool(
        latency_edit.assess(raw, trace, wording.parse_report(raw))
    )


def compare(data):
    lab._check(data)
    counts = {v: Counter() for v in lab.EXPECTED.values()}
    for block in data["trials"]:
        for arm, expected in lab.EXPECTED.items():
            rows = block[arm]
            base = lab._http(rows)
            old = _choice(base)
            current = _choice(base, template="current")
            arithmetic = _choice(base, template="arithmetic")
            # A positive preview is not an attribution. Separately ask if
            # moving it aside for the controlled latency investigation is supported.
            observations = lab._reader(rows, lab._controls(block, arm))
            check = refusal_review.review_scope(base, observations) if old else None
            # Only the evaluator sees these comparison pages when the policy stops.
            reference = lab.investigate(base, observations)
            _require(reference and reference[-1]["verdict"] == expected)
            row = counts[expected]
            row["cases"] += 1
            row["preview"] += old
            row["arithmetic_input"] += arithmetic
            row["current_prompt"] += current
            timing, proposed = _available(base)
            row["current_timing_note"] += timing
            row["current_rank_based_draft"] += proposed
            row["different"] += old != current
            row["rejected_below_upper"] += (
                base["rejected_ms"] < sorted([base["rejected_ms"], *base["ok_ms"]])[2]
            )
            row["reads"] += len(check["queries"]) if check else 0
            row["supported"] += bool(check and check["decision"] == "separate")
            row["held"] += bool(check and check["decision"] == "hold")
    return {
        "version": 1,
        "orders": data["orders"],
        "synthetic_transcript": True,
        "by_intervention": {k: dict(v) for k, v in counts.items()},
        "total": {k: sum(row[k] for row in counts.values()) for k in next(iter(counts.values()))},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("trials", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    result = compare(read_response(args.trials))
    write(args.out, result)
    print(json.dumps(result["total"]))


if __name__ == "__main__":
    main()
