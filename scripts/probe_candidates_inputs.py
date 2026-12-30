"""R291. Reuse the two published probe archives, without their old policy decisions.

Checkout uses route-local D (catalog) and L (checkout). T, P, X and Q are the
same physical cart, payment, currency and shipping readings on both routes.
The two buckets also share the same windows. Currency retains both sides as
one observation and only labels the entry intervention, never CPU pressure.
"""

from __future__ import annotations

from scripts import checkout_receiver_replay as checkout
from scripts import currency_probe_replay as currency
from scripts import harness_session as h

CHECKOUT = "cf552ee6e4d1983ed185eb4c763d1fc164f58de7320e7ce54d930016f2d03b7a"
CURRENCY = "55c550522523578bc218141aa316224f4dffa857187084c3066653ddd6863e83"
SHARED = checkout.choice.SHARED
# Logical targets by route, from the R166 intervention schedule. M is B's
# local checkout. B's permanent business delay is not an entry intervention.
TARGETS = {
    None: (None, None),
    "L": ("L", None),
    "M": (None, "L"),
    "D": ("D", None),
    "T": ("T", "T"),
}


def _source(path, digest):
    data = h.get(path)
    if h.digest(data) != digest:
        raise ValueError(f"changed public observations in {path.name}")
    return data


def _row(service, n, failed, unknown, slow):
    # n includes unknown outcomes but excludes failures. In a mixed interval
    # the slow fraction of *successful* probes cannot use n as its denominator.
    if (
        not all(type(x) is int and x >= 0 for x in (n, failed, unknown, slow))
        or max(unknown, slow) > n
    ):
        raise ValueError("invalid probe interval")
    success = n - unknown
    status = "ok"
    if failed:
        status = "failed"
    elif unknown:
        status = "unknown"
    elif success < 4:
        status = "short"
    return {
        "service": service,
        "success": success,
        "failed": failed,
        "unknown": unknown,
        "slow": slow if status == "ok" else None,
        "status": status,
    }


def _checkout(data):
    # The original replay validates both pages, all six route readings, the
    # shared counters, the delay order and queues before returning its views.
    decisions, views, _ = checkout.replay(data)
    groups = {"checkout100": [], "checkout25": []}
    for item, decision, view in zip(data["windows"], decisions, views, strict=True):
        for lane, target in zip("AB", TARGETS[item["delay"]], strict=True):
            probes = decision[lane]["probes"]
            for name, bucket in (("checkout100", "le"), ("checkout25", "le25")):
                rows = []
                for key, sample in probes.items():
                    physical = {"D": lane, "L": "L" if lane == "A" else "M"}.get(
                        key, key
                    )
                    obs = view["physical"][physical]
                    n = sample["count"]
                    checkout.require(
                        n == obs["success"] + obs["unknown"]
                        and sample[bucket] == obs[bucket]
                    )
                    rows.append(
                        _row(key, n, obs["failed"], obs["unknown"], n - sample[bucket])
                    )
                groups[name].append(
                    {"id": f"{item['stage']:02}{lane}", "target": target, "rows": rows}
                )
    return groups


def _currency(batch, data):
    # All windows, including any withheld by the old business policy.
    windows = currency.replay(batch, data)["windows"]
    result = []
    for window in windows:
        rows = []
        for lane in "AB":
            p = window[lane]["probe"]
            rows.append(_row(lane, p["n"], p["failures"], p["unknown"], p["slow100"]))
        result.append(
            {"id": f"{window['stage']:02}", "target": window["delay"], "rows": rows}
        )
    return result


def groups():
    """Read and verify both snapshots and return fresh lists of observations."""
    result = _checkout(_source(checkout.FILE, CHECKOUT))
    batches = _source(currency.FILE, CURRENCY)
    currency.require(len(batches) == 2)
    for i, batch in enumerate(batches, 1):
        result[f"currency{i}"] = _currency(i, batch)
    return result
