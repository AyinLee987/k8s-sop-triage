"""R329. Freeze a queue without labels, then score paired service choices."""

from collections import defaultdict
from fractions import Fraction
from random import Random

SEED = 202612329 + 3
BUDGETED = ("priority", "gap", "disagree")
POLICIES = (*BUDGETED, "free")
METHODS = ("first", "plain", "extra", *POLICIES, "baro", "trace")


def _require(test):
    if not test:
        raise ValueError("invalid queue record")


def _baro(metrics):
    """Use the supplied ranking and skip repeated metrics of the leading service."""
    if not metrics:
        return None, Fraction(0)
    best = metrics[0]
    name = best["name"].split("_")[0].replace("-db", "")
    top = Fraction(str(best["score"]))
    if top <= 0:
        return name, Fraction(0)
    runner = next(
        (
            Fraction(str(m["score"]))
            for m in metrics[1:]
            if m["name"].split("_")[0].replace("-db", "") != name
        ),
        Fraction(0),
    )
    return name, max(Fraction(0), top - max(0, runner)) / top


def _check(record, services, *, registration=False):
    if record is None:
        return
    fields = {"service", "dispatch"}
    if registration:
        fields.update(("read", "priority"))
    _require(type(record) is dict and record.keys() == fields)
    _require(record["service"] in services and record["dispatch"] in ("send", "hold"))
    if registration:
        _require(record["read"] in ("yes", "no"))
        _require(type(record["priority"]) is int and 0 <= record["priority"] <= 100)


def select(pages, first, budget=30):
    """No labels, continuation choices or trace contents enter the selection."""
    _require(pages and pages.keys() == first.keys())
    _require(type(budget) is int and 0 <= budget <= len(pages))
    order = sorted(pages)
    Random(SEED).shuffle(order)
    priority, gap, disagree = {}, {}, {}
    for k in order:
        rec = first[k]
        _check(rec, pages[k]["services"], registration=True)
        name, distance = _baro(pages[k]["metrics"])
        priority[k] = rec["priority"] if rec else -1
        gap[k] = distance if rec else 2  # Valid gaps are in [0, 1].
        disagree[k] = int(bool(name and rec["service"] != name)) if rec else -1
    # Stable sorts share one tie order, including the boundary of each queue.
    return {
        "budget": budget,
        "tie_order": order,
        "priority": sorted(order, key=priority.get, reverse=True)[:budget],
        "gap": sorted(order, key=gap.get)[:budget],
        "disagree": sorted(order, key=disagree.get, reverse=True)[:budget],
        "free": [k for k in order if first[k] and first[k]["read"] == "yes"],
    }


def _case(page, initial, final, truth, chosen):
    _require(final.keys() == {"plain", "extra"})
    services = page["services"]
    for rec in final.values():
        _check(rec, services)
        _require(initial is not None or rec is None)
    baro, gap = _baro(page["metrics"])
    trace = page["trace"]
    leader = trace[0].get("service") if trace else None
    records = {"first": initial, **final}
    options = {
        **records,
        **{m: final["extra" if m in chosen else "plain"] for m in POLICIES},
        "baro": {"service": baro} if baro in services else None,
        "trace": {"service": leader} if leader in services else None,
    }
    actual = truth["service"]
    return {
        "service": actual,
        "fault": truth["fault"],
        "in_pool": actual in services,
        "baro": baro,
        "gap": float(gap),
        "trace": leader,
        "trace_available": bool(trace),
        "selected": chosen,
        **records,
        "hits": {
            k: bool(v and v["service"] == actual and actual in services)
            for k, v in options.items()
        },
        "missing": [k for k, v in options.items() if v is None],
        "dispatch": {k: v.get("dispatch") if v else None for k, v in options.items()},
    }


def _change(rows, start, end):
    gains = [r for r in rows if r["hits"][end] and not r["hits"][start]]
    losses = [r for r in rows if r["hits"][start] and not r["hits"][end]]
    # The full-denominator score counts missing responses as misses. A switch
    # from a missing response is not evidence that a wrong choice was corrected.
    return {
        "gain": len(gains),
        "loss": len(losses),
        "net": len(gains) - len(losses),
        "from_missing": sum(start in r["missing"] for r in gains),
        "to_missing": sum(end in r["missing"] for r in losses),
        **{
            state: {
                "corrected": sum(r["dispatch"][start] == state for r in gains),
                "corrected_send": sum(
                    r["dispatch"][start] == state and r["dispatch"][end] == "send"
                    for r in gains
                ),
                "harmed": sum(
                    r["dispatch"][start] == state and end not in r["missing"]
                    for r in losses
                ),
                "harmed_send": sum(
                    r["dispatch"][start] == state and r["dispatch"][end] == "send"
                    for r in losses
                ),
            }
            for state in ("send", "hold")
        },
    }


def _paired(selected):
    """Compare both continuations with the same initial registration."""
    matched = [r for r in selected if r["first"] and r["plain"] and r["extra"]]
    out = {
        "n": len(selected),
        "paired": len(matched),
        "missing": len(selected) - len(matched),
    }
    for state in ("send", "hold"):
        group = [r["hits"] for r in matched if r["first"]["dispatch"] == state]
        out[state] = {
            "n": len(group),
            "wrong_first": sum(not x["first"] for x in group),
            "both_fix": sum(
                not x["first"] and x["plain"] and x["extra"] for x in group
            ),
            "plain_only_fix": sum(
                not x["first"] and x["plain"] and not x["extra"] for x in group
            ),
            "extra_only_fix": sum(
                not x["first"] and not x["plain"] and x["extra"] for x in group
            ),
            "both_harm": sum(
                x["first"] and not x["plain"] and not x["extra"] for x in group
            ),
            "plain_only_harm": sum(
                x["first"] and not x["plain"] and x["extra"] for x in group
            ),
            "extra_only_harm": sum(
                x["first"] and x["plain"] and not x["extra"] for x in group
            ),
        }
    return out


def _total(rows, method):
    picked = [
        r for r in rows if method in ("extra", "trace") or method in r["selected"]
    ]
    reads = [r for r in picked if r["first"] or method == "trace"]
    total = {
        "n": len(rows),
        "hits": sum(r["hits"][method] for r in rows),
        "missing": sum(method in r["missing"] for r in rows),
        "selected": len(picked),
        "reads": len(reads),
        "empty_reads": sum(not r["trace_available"] for r in reads),
    }
    if method not in ("baro", "trace"):
        for d in ("send", "hold"):
            group = [r for r in rows if r["dispatch"][method] == d]
            total[d] = {"n": len(group), "hits": sum(r["hits"][method] for r in group)}
        total["vs_first"] = _change(rows, "first", method)
        total["vs_plain"] = _change(rows, "plain", method)
    if method in (*POLICIES, "extra"):
        total["conditional"] = _paired(picked)
    return total


def _groups(rows, fields):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[f] for f in fields)].append(row)
    return [
        {
            **dict(zip(fields, values, strict=True)),
            "n": len(group),
            "hits": {m: sum(r["hits"][m] for r in group) for m in METHODS},
            "selected": {m: sum(m in r["selected"] for r in group) for m in POLICIES},
        }
        for values, group in sorted(groups.items())
    ]


def score(pages, first, final, truth, budget=30):
    """Use the plain continuation for every unselected slot, including voluntary holds."""
    chosen = select(pages, first, budget)
    _require(pages.keys() == final.keys() == truth.keys())
    cases = {
        k: _case(
            pages[k],
            first[k],
            final[k],
            truth[k],
            [m for m in POLICIES if k in chosen[m]],
        )
        for k in sorted(pages)
    }
    rows = list(cases.values())
    totals = {m: _total(rows, m) for m in METHODS}
    fraction = Fraction(budget, len(rows))
    plain = totals["plain"]["hits"]
    all_reads = totals["extra"]["vs_plain"]
    expected = plain + fraction * all_reads["net"]
    priority = totals["priority"]
    checks = {
        "beats_gap": priority["hits"] > totals["gap"]["hits"],
        "beats_disagree": priority["hits"] > totals["disagree"]["hits"],
        "beats_random": priority["hits"] > expected,
        "net_over_plain": priority["hits"] > plain,
        "no_more_harm": all(
            priority["vs_plain"]["loss"] <= totals[m]["vs_plain"]["loss"]
            for m in ("gap", "disagree")
        ),
    }
    return {
        "selection": chosen,
        "cases": cases,
        "totals": totals,
        "out_of_pool": [k for k, r in cases.items() if not r["in_pool"]],
        "random": {
            "expected_hits": list(expected.as_integer_ratio()),
            "expected_gain": list((fraction * all_reads["gain"]).as_integer_ratio()),
            "expected_loss": list((fraction * all_reads["loss"]).as_integer_ratio()),
        },
        "decision": {**checks, "worth_replication": all(checks.values())},
        "groups": {
            "service": _groups(rows, ["service"]),
            "fault": _groups(rows, ["fault"]),
            "pair": _groups(rows, ["service", "fault"]),
        },
    }
