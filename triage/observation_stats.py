"""Checks shared by live recovery decisions and offline repair replay."""

from __future__ import annotations

from triage import matched_bounds, traffic_scope

CHECKOUT_P50_LIMIT_MS = 200  # BoutiqueCheckoutSlow (monitoring/loki-rules-boutique.yaml)
_COUNTS = (
    "requests",
    "slow_180ms",
    "http_500",
    "duplicate_requests",
    "invalid_requests",
    "checkout_attempts",
    "checkout_succeeded",
    "checkout_5xx",
    "other_4xx",
    "slow_non_error",
    "checkout_failed",
    "card_rejected",
    "legacy_card_rejected",
    "excluded_health_lines",
)


# Only these exact routes have a fixed page contract in the root-mounted
# Boutique workload. POST /cart, unknown paths and missing methods do not.
_PAGES = (("home", "/"), ("cart", "/cart"))
_PAGE_FIELDS = tuple(f"{name}_get_{kind}xx" for name, _ in _PAGES for kind in (2, 4, 5))


def page_counts(rows):
    result = dict.fromkeys(_PAGE_FIELDS, 0)
    for row in rows:
        if row.method != "GET" or row.status // 100 not in (2, 4, 5):
            continue
        for name, path in _PAGES:
            if row.path == path:
                result[f"{name}_get_{row.status // 100}xx"] += 1
    return result


def _page_total(obs, kind):
    return sum(obs[f"{name}_get_{kind}xx"] for name, _ in _PAGES)


def _slow_order_bounds(obs):
    """Reachable slow checkout counts, splitting errors and non-errors independently."""
    orders = obs["checkout_attempts"]
    other = obs["requests"] - orders
    failed = obs["checkout_failed"]
    errors = obs["other_4xx"] + _other_server_errors(obs)
    healthy = obs["slow_non_error"]
    # Each slow request that cannot fit outside checkout must be an order.
    # Every other slow request may be an order until those slots run out.
    low = high = 0
    for slow, checkout, pages in (
        (healthy, orders - failed, other - errors),
        (obs["slow_180ms"] - healthy, failed, errors),
    ):
        if checkout < 0 or pages < 0 or not 0 <= slow <= checkout + pages:
            return None
        low += max(0, slow - pages)
        high += min(slow, checkout)
    return low, high


def consistent_slow_orders(obs, slow_orders):
    """Check a proposed intersection without exposing the status breakdown."""
    keys = (
        "requests", "checkout_attempts", "checkout_failed", "checkout_5xx", "other_4xx",
        "http_500", "slow_180ms", "slow_non_error",
    )
    if type(slow_orders) is not int or any(type(obs.get(key)) is not int for key in keys):
        return False
    bounds = _slow_order_bounds(obs)
    return bounds is not None and bounds[0] <= slow_orders <= bounds[1]


def _valid_pages(obs):
    if obs["observation_revision"] == traffic_scope.PREVIOUS_OBSERVATION:
        return not any(k in obs for k in _PAGE_FIELDS)
    other = obs["requests"] - obs["checkout_attempts"]
    return (
        all(type(obs.get(k)) is int and obs[k] >= 0 for k in _PAGE_FIELDS)
        and _page_total(obs, 4) <= obs["other_4xx"]
        and _page_total(obs, 5) <= _other_server_errors(obs)
        and _page_total(obs, 2) <= other - obs["other_4xx"] - _other_server_errors(obs)
    )


def page_unchecked(before, after):
    """Do not replace a known faulty baseline with a window lacking any usable follow-up."""
    if before.get("observation_revision") != traffic_scope.OBSERVATION_REVISION:
        return False
    if after.get("observation_revision") != before["observation_revision"]:
        return True
    return any(
        (before[prefix + "4xx"] or before[prefix + "5xx"])
        and not any(after[prefix + kind] for kind in ("2xx", "4xx", "5xx"))
        for prefix in (name + "_get_" for name, _ in _PAGES)
    )


def page_refusals(obs):
    if obs.get("observation_revision") != traffic_scope.OBSERVATION_REVISION:
        return 0
    return _page_total(obs, 4)


def page_veto(before, after):
    """After validation only. Distinguish missing follow-up from an explicit failure."""
    if after.get("observation_revision") != traffic_scope.OBSERVATION_REVISION:
        return None
    for key, path in _PAGES:
        prefix = key + "_get_"
        if after[prefix + "4xx"]:
            return f"操作后观察到 GET {path} 返回 4xx。"
        if after[prefix + "5xx"] > before[prefix + "5xx"]:
            return f"操作后 GET {path} 返回 5xx 的次数增加。"
        if (before[prefix + "4xx"] or before[prefix + "5xx"]) and not after[prefix + "2xx"]:
            return f"此前 GET {path} 有失败，操作后没有观察到同一路径的 GET 2xx。"
    previous = _other_server_errors(before) - _page_total(before, 5)
    if _other_server_errors(after) - _page_total(after, 5) > previous:
        return "操作后其他非下单请求返回 5xx 的次数增加。"
    return None


def _other_server_errors(obs):
    return obs["http_500"] - obs["checkout_5xx"]


def _non_errors(obs):
    # Redirects are normal for adding a cart item and changing currency.
    # Checkout, unlike these routes, requires an actual 2xx completion.
    return obs["requests"] - obs["checkout_failed"] - _other_server_errors(obs) - obs["other_4xx"]


def regression(before, after):
    """Veto transferred failures or a rate more than twice the prior rate.

    Use raw counts. A small change in traffic alone can change the last
    digit of a fraction. This guard is a policy, not a significance test.
    """
    if _other_server_errors(after) > _other_server_errors(before):
        return True
    for count, total in (("http_500", "requests"), ("checkout_failed", "checkout_attempts")):
        old = before[count] - before["card_rejected"]
        new = after[count] - after["card_rejected"]
        if new and (not old or new * before[total] > 2 * old * after[total]):
            return True
    return False


def non_error_latency_improved(before, after):
    """A smaller share of slow non-error responses must corroborate a faster site."""
    old, new = _non_errors(before), _non_errors(after)
    return old > 0 and new > 0 and after["slow_non_error"] * old < before["slow_non_error"] * new


def recovered(obs: dict) -> bool:
    """Apply the live gate to populated counters, ignoring the stored verdict."""
    return bool(
        not obs.get("observation_error")
        and not page_refusals(obs)
        and obs["requests"] >= 30
        and obs["slow_180ms"] * 50 <= obs["requests"]
        and obs["checkout_succeeded"]
        and obs["http_500"] == obs["checkout_failed"] == obs["card_rejected"]
        and obs["checkout_p50_ms"] <= CHECKOUT_P50_LIMIT_MS
    )


def _duration(ms):
    return type(ms) in (float, int) and 0 <= ms < 2**63


def valid_clock(obs):
    """Keep clock labels and numeric measurements paired, including a zero-wait poll."""
    if obs.get("summary_revision") != traffic_scope.SUMMARY_REVISION:
        return "seconds_basis" not in obs
    basis, seconds = obs.get("seconds_basis"), obs.get("seconds")
    if not _duration(seconds) or int(seconds) != seconds:
        return False
    if basis == traffic_scope.POLL_WAIT:
        return True
    if type(seconds) is not int:
        return False
    since = obs.get("since")
    if basis == traffic_scope.ELAPSED:
        return since in (None, "")
    if basis != traffic_scope.SINCE or not isinstance(since, str) or len(since) != 20 or not since.isascii():
        return False
    try:
        from datetime import datetime

        datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def current(obs, basis) -> bool:
    """Only the current collector and the requested clock may supply a new batch."""
    return (
        isinstance(obs, dict)
        and obs.get("seconds_basis") == basis
        and all(obs.get(k) == value for k, value in traffic_scope.revisions().items())
        and consistent_observation(obs)
    )


def consistent_observation(obs: dict) -> bool:
    """Check the new aggregate format, including explicit failed reads.

    Unversioned archives retain their original verdict and checks. No aggregate
    can establish that the source really contained every reported request.
    """
    if not isinstance(obs, dict):
        return False
    if "observation_revision" not in obs:
        # A timed summary has never been written without a versioned aggregate.
        return "seconds_basis" not in obs and obs.get("summary_revision") != traffic_scope.SUMMARY_REVISION
    if (
        not valid_clock(obs)
        or (obs["observation_revision"], obs.get("summary_revision"))
        not in (
            (traffic_scope.OBSERVATION_REVISION, traffic_scope.SUMMARY_REVISION),
            (traffic_scope.OBSERVATION_REVISION, traffic_scope.PAGE_SUMMARY),
            (traffic_scope.PREVIOUS_OBSERVATION, traffic_scope.PREVIOUS_SUMMARY),
        )
        or obs.get("traffic_scope") != traffic_scope.CURRENT
        or not _duration(obs.get("seconds"))
        or any(type(obs.get(k)) is not int or obs[k] < 0 for k in _COUNTS)
    ):
        return False

    n, slow = obs["requests"], obs["slow_180ms"]
    orders, good, failed = obs["checkout_attempts"], obs["checkout_succeeded"], obs["checkout_failed"]
    card = obs["card_rejected"]
    if (
        not _valid_pages(obs)
        or slow > n
        or good + failed != orders
        or orders > n
        or not card <= obs["checkout_5xx"] <= min(failed, obs["http_500"])
        or _other_server_errors(obs) + obs["other_4xx"] > n - orders
        or obs["slow_non_error"] > min(slow, _non_errors(obs))
        or slow - obs["slow_non_error"] > n - _non_errors(obs)
        or obs["legacy_card_rejected"] not in (0, card)
    ):
        return False

    if not all(k in obs for k in ("checkout_p50_ms", "share_slow", "p50_ms", "p90_ms", "p99_ms")):
        return False
    order_ms = obs["checkout_p50_ms"]
    if not (_duration(order_ms) if orders else order_ms is None):
        return False
    share = obs["share_slow"]
    times = [obs[key] for key in ("p50_ms", "p90_ms", "p99_ms")]
    if n:
        if type(share) not in (float, int) or share != round(slow / n, 3):
            return False
        if any(type(ms) is not int or not _duration(ms) for ms in times):
            return False
        bounds = _slow_order_bounds(obs)
        if bounds is None or not matched_bounds.compatible_ranks(obs, bounds):
            return False
    elif share is not None or any(ms is not None for ms in times) or obs["duplicate_requests"]:
        return False

    error = obs.get("observation_error")
    if "observation_error" in obs and error not in (
        "frontend_logs_unavailable",
        "invalid_request_complete",
        "inconsistent_frontend_window",
    ):
        return False
    if (error == "invalid_request_complete") != bool(obs["invalid_requests"]):
        return False
    if error == "frontend_logs_unavailable" and (n or obs["excluded_health_lines"]):
        return False
    return obs.get("resolved") is recovered(obs)
