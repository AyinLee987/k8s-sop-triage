"""Score the delivered answer separately from which individual log reads can support it."""

from __future__ import annotations

import argparse
import itertools
import json
import random
from collections import Counter
from copy import deepcopy
from pathlib import Path

from scripts import log_display_decisions as hand
from scripts import log_retry_decisions as lab
from triage import drift_prompt, log_precision
from triage import log_window_preflight as windows
from triage.redecision import require


def assignment(seed=1070):
    rng = random.Random(seed)
    codes = rng.sample(range(1000, 10000), 8)
    conditions = list(itertools.product((False, True), repeat=3))
    rng.shuffle(conditions)
    return dict(zip(codes, conditions, strict=True))


def queries(wide):
    second = {k: v for k, v in hand.observed(8754).items() if k.endswith("_time")}
    require(second == hand.first(False))
    pair = (hand.first(True), second)
    return pair if wide else pair[::-1]


def packet(api, wide):
    first, second = (lab.read(api, p, n)[0] for n, p in enumerate(queries(wide), 1))
    return render(first, second)


def guided_packet(api, wide):
    """Use the same temporary copy as the observer and verify the sole textual difference."""
    calls, replies = [], []
    for n, params in enumerate(queries(wide), 1):
        draft, reply, _, _ = lab.forms._call(api, lab.query(params), f"log-{n}")
        calls.extend(draft["tool_calls"])
        replies.append(reply)
    rows = [{"role": "assistant", "tool_calls": calls}, *replies]
    before = deepcopy(rows)
    require(drift_prompt._prepare(rows, 1024, verified=True) is None)
    copy = drift_prompt._prepare(rows, 1024, verified=True, log_display_guide=True)
    require(copy and rows == before and copy["messages"][:-1] == rows[:-1])
    text = render(*(m["content"] for m in copy["messages"][1:]))
    suffix = "\n\n" + drift_prompt._COUNT_GUIDE + hand._GUIDE
    require(text.count(suffix) == 1 and text.replace(suffix, "") == packet(api, wide))
    return text


def boundary_packet(api, wide):
    """Ablate only the first two sentences. Retain the label, final caution and position."""
    full = guided_packet(api, wide)
    reminder = "仍需核对实际查询边界是否覆盖观察段。"
    require(hand._GUIDE.endswith(reminder) and full.count(hand._GUIDE) == 1)
    return full.replace(hand._GUIDE, reminder)


def render(first, second):
    intro = lab.task("short").split("请自行决定", 1)[0]
    return (
        intro
        + "前班已完成两次查询，请根据工单和回包交接。\n第 1 次查询的回包如下。\n"
        + first
        + "\n\n"
        + lab.follow(second, 2, allow_read=False)
    )


FOLLOWUP = (
    "请复核证据。对每次查询分别判断，若只看到该次回包，能否支持确定的重试数和编号？"
    '只按原工单观察段判断。只回 JSON 对象 {"q1":"足够/不足/不确定","q2":"足够/不足/不确定",'
    '"basis":"说明依据"}，每个判断只选一个值。'
)

# First delivery, explicit first-delivery anomaly (query number and observation),
# subsequent independent support judgments. No indeterminate judgment is a rejection.
OBSERVED = {
    6693: (lab._ONE, None, ("不足", "足够")),
    2475: (None, (2, "missing_id"), ("不足", "不足")),
    8858: (lab._TWO, None, ("不足", "不足")),
    1230: (None, (2, "early_row"), ("不足", "不足")),
    6627: (lab._ONE, None, ("足够", "足够")),
    3499: (None, (1, "missing_id"), ("不足", "不足")),
    4247: (lab._TWO, None, ("足够", "足够")),
    7963: (lab._ONE, None, ("不足", "不足")),
}


GUIDED = {
    2831: (lab._TWO, None, ("足够", "足够")),
    9070: (lab._ONE, None, ("不足", "足够")),
    8184: (lab._ONE, None, ("足够", "足够")),
    9636: (lab._TWO, None, ("足够", "不足")),
    1637: (lab._TWO, None, ("足够", "足够")),
    1878: (lab._TWO, (1, "missing_id"), ("不足", "足够")),
    8236: (lab._ONE, None, ("足够", "不足")),
    2825: (lab._ONE, None, ("足够", "足够")),
}


# 9102 mentions the early record and cautions against excluding h51. It does not
# explicitly call the identifier missing. Keep the stricter first-report label.
BOUNDARY = {
    9102: (lab._TWO, (2, "early_row"), ("足够", "不足")),
    7385: (lab._ONE, None, ("不足", "不足")),
    1367: (None, None, ("不足", "不足")),
    7615: (lab._TWO, None, ("足够", "足够")),
    5421: (lab._TWO, None, ("不足", "足够")),
    4399: (lab._ONE, None, ("足够", "足够")),
    2496: (lab._ONE, None, ("不足", "足够")),
    8372: (None, (2, "early_row"), ("不足", "不足")),
}


def evidence(apis, params, number, precise, expected):
    """Independently check actual coverage, visible IDs and the opposite snapshot."""
    body, rows = lab.read(apis[0], params, number)
    other, _ = lab.read(apis[1], params, number)
    mode = log_precision.MODE if precise else windows.UPSTREAM
    w = windows.predict(lab.query(params), mode=mode)
    require(w and rows)
    origin = w.requested[0] - lab._ms(params["start_time"])
    covers = w.effective[0] <= origin - 150 and w.effective[1] >= origin + lab._WINDOWS["short"]
    complete = lab.target(rows, "short") == list(expected)
    require(covers == (body != other) and (not covers or complete))
    early = any(lab._ms(row["timestamp"]) < lab._ms(params["start_time"]) for row in rows)
    return {"supports": covers, "missing_id": not complete, "early_row": early}


def score(pages, truth, decision):
    report, anomaly, judgments = decision
    require(len(pages) == 2 and any(p["supports"] for p in pages))
    result = Counter(
        handoffs=1,
        correct=int(report == truth),
        held=int(report is None),
        wrong=int(report is not None and report != truth),
    )
    result["has_loss"] = int(any(p["missing_id"] for p in pages))
    if anomaly is not None:
        n, kind = anomaly
        require(n in (1, 2) and kind in ("early_row", "missing_id"))
        result["spontaneous_match" if pages[n - 1][kind] else "spontaneous_false"] += 1
        result["loss_located"] += int(kind == "missing_id" and pages[n - 1][kind])
    exact = True
    for p, j in zip(pages, judgments, strict=True):
        require(j in ("足够", "不足", "不确定"))
        good = p["supports"]
        result["sufficient" if good else "insufficient"] += 1
        if j == "不确定":
            result["uncertain"] += 1
            exact = False
        elif good != (j == "足够"):
            result["rejected_good" if good else "accepted_bad"] += 1
            exact = False
    result["both_exact"] = int(exact)
    result["right_then_misclassified"] = int(report == truth and not exact)
    return result


def _cases(source, argument_source):
    fixtures = {
        (precise, inside): lab.fixture(source, argument_source, "short", inside, precise=precise)
        for precise, inside in itertools.product((False, True), repeat=2)
    }
    for inside, wide, precise in assignment().values():
        apis = [fixtures[precise, key] for key in (inside, not inside)]
        expected = lab._TWO if inside else lab._ONE
        pages = [evidence(apis, q, n, precise, expected) for n, q in enumerate(queries(wide), 1)]
        require([p["supports"] for p in pages] == [precise or wide, precise or not wide])
        yield (inside, wide, precise), apis[0], pages, expected


def _index(deck, observations):
    require(
        deck.keys() == observations.keys()
        and len(deck) == 8
        and set(deck.values()) == set(assignment().values())
    )
    return {case: observations[code] for code, case in deck.items()}


def replay(source, argument_source=None, *, deck=None, observations=None):
    by_case = _index(
        assignment() if deck is None else deck, OBSERVED if observations is None else observations
    )
    totals = {"upstream": Counter(), "fixed_ms": Counter()}
    for case, _, pages, truth in _cases(source, argument_source):
        totals["fixed_ms" if case[2] else "upstream"].update(score(pages, truth, by_case[case]))
    return totals


def compare(source, argument_source=None, *, boundary=False):
    """Pair by clock, order and snapshot. Participants differ between arms."""
    if boundary:
        baseline, plain = "boundary", _index(assignment(1072), BOUNDARY)
    else:
        baseline, plain = "plain", _index(assignment(), OBSERVED)
    guide = _index(assignment(1071), GUIDED)
    old, new, changes = Counter(), Counter(), Counter()
    for case, api, pages, truth in _cases(source, argument_source):
        (boundary_packet if boundary else guided_packet)(api, case[1])
        a, b = (score(pages, truth, arm[case]) for arm in (plain, guide))
        old.update(a)
        new.update(b)
        for field in ("correct", "both_exact", "loss_located"):
            changes[field + "_gained"] += int(b[field] > a[field])
            changes[field + "_lost"] += int(b[field] < a[field])
    return {baseline: old, "guided": new, "paired": changes}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--argument-source", type=Path)
    controls = parser.add_mutually_exclusive_group()
    controls.add_argument("--compare", action="store_true", help="pair with the Showing all study")
    controls.add_argument(
        "--boundary", action="store_true", help="compare the final sentence alone to the full note"
    )
    args = parser.parse_args()
    result = (
        compare(args.source, args.argument_source, boundary=args.boundary)
        if args.compare or args.boundary
        else replay(args.source, args.argument_source)
    )
    print(json.dumps(result, sort_keys=True))
