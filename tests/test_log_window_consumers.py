"""Compare paired offsets with known absolute intervals on synthetic visible pages."""

import json
from datetime import datetime, timedelta

import pytest
import test_cart_followup as cart
import test_currency_timing as currency
import test_log_funnel as funnel
import test_payment_review as payment
import test_recommendation_review as recommendation
import test_redirect_history as redirect
import test_series_window as series
import test_visible_claims as claims
from test_log_coverage import record

from triage import series_coverage
from triage.trajectory import review


def _query(raw, service, now, left, right):
    """Keep the request, visible reply and saved result together, even for reversed replies."""
    messages = raw["messages"]
    (req,) = (
        req
        for msg in messages
        for req in msg.get("tool_calls", [])
        if req["function"]["name"] == "fetch_pod_logs"
        and json.loads(req["function"]["arguments"])["pod_name"].startswith(service + "-")
    )
    args = json.loads(req["function"]["arguments"])
    args.update(start_time=left, end_time=right)
    req["function"]["arguments"] = json.dumps(args)
    reply = next(m for m in messages if m.get("tool_call_id") == req["id"])
    footer = f"- Query executed at: {now} (UTC)\n- Log time range: {left} (UTC) to {right} (UTC)"
    reply["content"] = reply["content"].replace("- Pod:", footer + "\n- Pod:")
    saved = next(c for c in raw["tool_calls"] if c["tool_call_id"] == req["id"])
    saved["result"].update(data=reply["content"], params=args)
    return raw


def _cart():
    page = cart.logs(cart.failed(), cart.event(1_700_000, "placing order"), cart.event(9_900_000))
    return record([page])


_NOW = "2027-02-03T03:05:20Z"


@pytest.mark.parametrize(
    "make,service,now,read",
    [
        (currency.example, currency.MONEY, _NOW, currency.inspect),
        (payment.sample, payment.PAY, _NOW, payment.inspect),
        (series._raw, payment.PAY, _NOW, lambda r: series_coverage.inspect(r, window=True)),
        (recommendation.scene, "recommendationservice", "2025-01-01T00:01:15Z", recommendation.run),
        (_cart, "frontend", "2026-03-01T08:10:16Z", lambda r: cart.inspect(r, review(r))),
        (
            lambda: redirect.history(redirect.logs(*redirect.hops())),
            "frontend",
            "2026-03-01T08:01:16Z",
            lambda r: redirect.sequences(r, review(r)),
        ),
    ],
)
@pytest.mark.parametrize(
    "left,right,first,last,eligible",
    [
        ("-60", "-30", -90, -30, True),
        ("-30", "-60", -90, -60, True),
        ("-60", -30, -90, -30, True),
        (-120, "-30", -150, -120, False),
    ],
)
def test_same_evidence_as_explicit_window(make, service, now, read, left, right, first, last, eligible):
    # The tested page contains events around T-75. Integers stand for absolute UTC timestamps.
    def bound(value):
        if isinstance(value, str):
            return value
        return (datetime.fromisoformat(now) + timedelta(seconds=value)).strftime("%Y-%m-%dT%H:%M:%SZ")

    explicit = read(_query(make(), service, now, bound(first), bound(last)))
    assert bool(explicit) is eligible
    assert read(_query(make(), service, now, bound(left), bound(right))) == explicit


@pytest.mark.parametrize("now,eligible", [("14:02:15", True), ("14:03:00", False)])
def test_frontend_exclusion_only_changes_on_in_window_error(now, eligible):
    raw = record([claims.logs(*claims.pair())], obj="frontend", why="CPU 正常，日志无错误；无重启。")
    trace, _, plan = claims.run(_query(raw, "frontend", f"2026-01-02T{now}Z", "-60", "-30"))
    assert bool(claims.find(trace)) is eligible
    assert bool(plan) is eligible


def test_funnel_keeps_counts_when_end_offset_exceeds_lookback():
    args, body = funnel.page()
    args.update(start_time="-30", end_time="-60")
    body = body.replace("-60 (UTC) to now (UTC)", "-30 (UTC) to -60 (UTC)").replace(
        "Started: 1 minute before end time",
        "Started: 30 seconds before end time | Ended: 1 minute before end time",
    )
    raw = funnel.record((args, body))
    (row,) = funnel.pages(raw, review(raw))
    assert (row["matched"], row["available"], row["shown"]) == (120, 32, 1)
