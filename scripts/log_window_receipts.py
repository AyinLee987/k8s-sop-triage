"""Compare real TimeFilter observations to identical tool messages, using only synthetic snapshots."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import product
from pathlib import Path
from threading import Barrier
from typing import NamedTuple

from scripts import log_delivery_repro as delivery
from scripts import log_page_support as study
from scripts import log_support_evidence as evidence
from triage import log_funnel, log_observer
from triage.redecision import require


class Case(NamedTuple):
    inside: bool
    early: bool
    wide: bool


def harness(source, enabled, precise, **options):
    lab = study.lab

    def params(api, case, start, end):
        return api.FetchPodLogsParams(**lab.query(study.hand.first(case.wide)))

    return delivery._harness(
        source,
        enabled,
        params_for=params,
        window_bounds=True,
        precise=precise,
        synthetic_input=lambda case: lab.snapshot("short", case.inside, early=case.early),
        clock=lab.forms._Clock,
        **options,
    )


def _covers(params, info):
    """Whether the actual filter spanned the ticket. No mode, opposite world or IDs as inputs."""
    start = study.lab._ms(params["start_time"]) + info["start_shift_ms"]
    end = study.lab._ms(params["end_time"]) + info["end_shift_ms"]
    return start <= -150 and end >= study.lab._WINDOWS["short"]


def _ambiguous(rows):
    # Only the no-early-row cases. Group the actual dual-page handoff with and without receipt text.
    plain, annotated, single = [], [], []
    for precise, inside in product((False, True), repeat=2):
        wide, narrow = (rows[precise, Case(inside, False, w)] for w in (True, False))
        body = study.render(wide.message["content"], narrow.message["content"])
        extra = [log_observer.describe(row.note) for row in (wide, narrow)]
        truth = study.lab._TWO if inside else study.lab._ONE
        args = (precise, truth, precise)
        plain.append((body, *args))
        annotated.append((body + "\n" + "\n".join(extra), *args))
        single.append((narrow.message["content"] + "\n" + extra[1], *args))
    before, after, alone = map(evidence.collisions, (plain, annotated, single))
    require(before["coverage"]["underdetermined"] == 2 and after["coverage"]["underdetermined"] == 0)
    require(alone["answer"]["underdetermined"] == 2 and after["answer"]["underdetermined"] == 0)
    return {
        "pair_unknown_before": before["coverage"]["underdetermined"],
        "pair_unknown_after": after["coverage"]["underdetermined"],
        "single_answer_unknown": alone["answer"]["underdetermined"],
    }


def _submillisecond(source):
    """Reproduce the actual parser resolution at the upper endpoint, not nanosecond coverage."""
    sample = delivery.stages.Case(((830, "error private"),), limit=1)
    body = delivery.stages._input(sample)
    require(body.count(".830Z") == 1)
    pages = []
    for raw, expected in ((".830999999Z", 1), (".831000001Z", 0)):

        def synthetic_input(_, stamp=raw):
            return body.replace(".830Z", stamp)

        options = {"synthetic_input": synthetic_input}
        observed = delivery._harness(source, True, window_bounds=True, **options)
        corrected = delivery._harness(source, False, precise=True, **options)
        row = observed(sample, start=500, end=830)
        pages.append(row.message)
        require(row.call.result.status.value == "no_data" and row.note["requested_hits"] == expected)
        require("工具解析的毫秒时间" in log_observer.describe(row.note))
        result = corrected(sample, start=500, end=830).call.result
        require(result.status.value == ("success" if expected else "no_data"))
    require(pages[0] == pages[1])
    return len(pages)


def _empty_pairs(source):
    """An independent fixed-ms execution checks the projection. Never read twice in the observer."""
    normal = delivery._harness(source, False)
    watched = delivery._harness(source, True, window_bounds=True)
    fixed = delivery._harness(source, False, precise=True)
    fixed_watched = delivery._harness(source, True, precise=True, window_bounds=True)
    case = delivery.stages.Case
    twins = checked = above_cap = 0
    for end, inside in ((830, (500, 620, 830)), (1350, (1001, 1180, 1350))):
        for count in (1, 3):
            pages = []
            for present in (True, False):
                times = inside[:count] if present else tuple(end + n + 1 for n in range(count))
                sample = case(tuple((at, "error private") for at in times), limit=1)
                kw = {"start": 500, "end": end}
                old = watched(sample, **kw)
                delivery._same(normal(sample, **kw), old)
                require(old.call.result.status.value == "no_data" and old.note)
                pages.append(old.message)
                new = fixed_watched(sample, **kw)
                delivery._same(fixed(sample, **kw), new)
                if present:
                    result = new.call.result
                    require(result.status.value == "success")
                    totals = log_funnel.visible_totals(result.params, result.data)
                    require(totals and totals["available"] == count and totals["shown"] == 1)
                    require((new.note is None) == (count > 1))
                    actual = totals["available"]
                    above_cap += int(actual > 1)
                else:
                    require(new.call.result.status.value == "no_data" and new.note["requested_hits"] == 0)
                    actual = 0
                require(
                    old.note["requested_hits"] == actual and "private" not in log_observer.describe(old.note)
                )
                checked += 1
            require(pages[0] == pages[1])
            twins += 1
    controls = [
        case(()),
        case(((510, "ordinary"),)),
        case(((520, "error"),), exclude="error"),
        case(((None, "error"),)),
        case(((530, "error"),), include="e.*r"),
    ]
    for sample in controls:
        before, after = (f(sample, start=500, end=830) for f in (normal, watched))
        delivery._same(before, after)
        require(after.receipt is None and after.note is None)
    return {
        "same_empty_pairs": twins,
        "independent_checks": checked,
        "above_display_cap": above_cap,
        "abstentions": len(controls),
    }


def run(source):
    cases = [Case(*c) for c in product((False, True), repeat=3)]
    rows = {}
    for precise in (False, True):
        original = harness(source, False, precise)
        observed = harness(source, True, precise)
        plain = [original(c) for c in cases]
        gate = Barrier(len(cases), timeout=20)
        with ThreadPoolExecutor(max_workers=len(cases)) as pool:
            after = list(pool.map(partial(observed, gate=gate), cases))
        for case, before, row in zip(cases, plain, after, strict=True):
            delivery._same(before, row)
            # Check that the earlier study's fixture rendered exactly the same page.
            api = study.lab.fixture(source, None, "short", case.inside, precise=precise, early=case.early)
            request = study.hand.first(case.wide)
            _, message, _, _ = study.lab.forms._call(api, study.lab.query(request), "same-id")
            require(row.message == message and row.receipt and row.note["check"] == "window")
            require(_covers(request, row.note) == (case.wide or precise))
            expected = (0, 0) if precise or case.wide else (-849, -301)
            require((row.note["start_shift_ms"], row.note["end_shift_ms"]) == expected)
            rows[precise, case] = row
        cut = len(plain[0].call.result.data) - 1
        clipped = observed(cases[0], budget=cut)
        delivery._same(original(cases[0], budget=cut), clipped)
        require(clipped.receipt is None and clipped.note is None)

    swaps = 0
    for a in rows.values():
        for b in rows.values():
            if a is b:
                continue
            require(a.receipt.visible(b.request, b.call, b.message) is None)
            require(a.receipt.visible(a.request, b.call, a.message) is None)
            require(a.receipt.visible(b.request, a.call, a.message) is None)
            swaps += 3
    previous = harness(source, True, False, previous_failure="unavailable")(cases[0])
    require(
        previous.note["previous"] == "failed" and "前一容器读取失败" in log_observer.describe(previous.note)
    )
    return {
        "observed": len(rows),
        "verified_identical": len(rows),
        "swaps_rejected": swaps,
        "reads_per_call": 2,
        "clipping_controls": 2,
        "previous_failure_controls": 1,
        **_ambiguous(rows),
        "empty": _empty_pairs(source),
        "parser_precision_checks": _submillisecond(source),
        "live_model_calls": 0,
        "live_tool_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.source), sort_keys=True))
