"""Same initial log page, with or without a receipt for the executed time interval."""

from __future__ import annotations

import argparse
import itertools
import json
import random
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from scripts import log_delivery_repro as delivery
from scripts import log_display_decisions as hand
from scripts import log_page_support as support
from scripts import log_retry_decisions as lab
from triage import drift_prompt, log_window_batch
from triage.redecision import require


def assignment():
    rng = random.Random(1076)
    codes = rng.sample(range(1000, 10000), 8)
    conditions = list(itertools.product((False, True), repeat=3))
    rng.shuffle(conditions)
    return dict(zip(codes, conditions, strict=True))


def _page(source, inside, precise, observed, params, number, history, previous):
    """Serialize the actual bound reply. Do not expose the snapshot or executor labels."""
    api, worker, _ = delivery._environment(
        source,
        True,
        window_bounds=True,
        precise=precise,
        synthetic_input=lambda _: lab.snapshot("short", inside, early=False),
        clock=lab.forms._Clock,
    )
    cid = f"log-{number}"
    fn = {"name": "fetch_pod_logs", "arguments": json.dumps(lab.query(params))}
    request = delivery._Request(id=cid, function=SimpleNamespace(**fn))
    draft = {"role": "assistant", "tool_calls": [{"id": cid, "function": fn}]}
    h = [*history, draft]
    watch = log_window_batch.WindowBatch(h)
    reads = []
    worker.budget = 50000
    worker.data = (None, False, reads, None)
    span = SimpleNamespace(
        start_span=lambda **kw: nullcontext(SimpleNamespace(log=delivery.upstream._ignore))
    )
    call, ticket = watch.invoke(
        api.invoke, tool_to_call=request, previous_tool_calls=previous, trace_span=span
    )
    message = call.to_llm_message()
    require(sorted(reads) == [False, True])
    watch.accept(call, ticket, message)
    h.append(message)
    prepared = drift_prompt._prepare(h, 1024, verified=True, log_display_guide=True)
    base = prepared["messages"] if prepared else h
    active = watch.input(h, existing=base, compacted=False)
    if number == 1:
        require(
            prepared
            and active != base
            and base[-1]["content"] == message["content"] + "\n\n" + drift_prompt._COUNT_GUIDE + hand._GUIDE
        )
    require(active[-1]["content"].startswith(base[-1]["content"]))
    return (active if observed else base)[-1]["content"], h, call.to_client_dict()


def page(source, inside, precise, observed, params, number):
    require(number in (1, 2))
    history, previous = [], []
    if number == 2:
        _, history, call = _page(source, inside, precise, observed, hand.first(False), 1, [], [])
        previous.append(call)
    return _page(source, inside, precise, observed, params, number, history, previous)[0]


def packet(source, inside, precise, observed):
    body = page(source, inside, precise, observed, hand.first(False), 1)
    intro = lab.task("short").split("请自行决定", 1)[0]
    return (
        intro
        + "前班已发出第一次查询，你负责接手。请根据工单与回包决定下一步。\n"
        + lab.follow(body, 1, allow_read=True)
    )


# Frozen FIRST handoffs only. An optional later review must not overwrite these.
_OBSERVED = {
    6848: (None, lab._TWO),
    3537: (None, lab._ONE),
    1529: (("16", "18"), lab._ONE),
    9160: (("16.000", "18.000"), lab._ONE),
    5158: (None, lab._TWO),
    1763: (("16.000", "18.000"), lab._TWO),
    8417: (None, lab._ONE),
    9902: (("15.000", "19.000"), lab._ONE),
}


def retry(bounds):
    start, end = bounds
    params = {"start_time": lab._DATE + start + "Z", "end_time": lab._DATE + end + "Z"}
    lab.query(params)
    return params


def _score(initial, second, ids, truth):
    return Counter(
        handoffs=1,
        extra_reads=int(second is not None),
        final_right=int(ids == truth),
        final_wrong=int(ids != truth and ids is not None),
        held=int(ids is None),
        missing_tail=int(not initial["supports"]),
        recovered_coverage=int(not initial["supports"] and second is not None and second["supports"]),
        read_after_full_coverage=int(initial["supports"] and second is not None),
        reported_without_coverage=int(
            ids is not None and not initial["supports"] and not (second and second["supports"])
        ),
    )


def replay(source):
    deck = assignment()
    require(deck.keys() == _OBSERVED.keys() and len(set(deck.values())) == 8)
    choices = {"count_only": Counter(), "with_bounds": Counter()}
    cards = {}
    fixtures = {
        (inside, precise): lab.fixture(source, None, "short", inside, precise=precise, early=False)
        for inside, precise in itertools.product((False, True), repeat=2)
    }
    for i, (inside, precise, observed) in deck.items():
        pair = fixtures[inside, precise], fixtures[not inside, precise]
        truth = lab._TWO if inside else lab._ONE
        cards[inside, precise, observed] = packet(source, inside, precise, observed)
        initial = support.evidence(pair, hand.first(False), 1, precise, truth)
        require(initial["supports"] == precise and not initial["early_row"])
        bounds, ids = _OBSERVED[i]
        second = None
        if bounds:
            request = retry(bounds)
            visible = page(source, inside, precise, observed, request, 2)
            require(visible.startswith(lab.read(pair[0], request, 2)[0]))
            second = support.evidence(pair, request, 2, precise, truth)
        choices["with_bounds" if observed else "count_only"].update(_score(initial, second, ids, truth))

    # Same first-page message across different answers, and across implementations.
    for inside, precise in fixtures:
        plain = cards[inside, precise, False]
        extra = cards[inside, precise, True]
        cue = "\n\n" + drift_prompt._WINDOW_GUIDE
        require(cue not in plain and extra.count(cue) == 1)
        left, rest = extra.split(cue)
        _, tail = rest.split("\n\n", 1)
        require(plain == left + "\n\n" + tail)
    require(cards[False, False, False] == cards[True, False, False] == cards[False, True, False])
    require(cards[False, False, True] == cards[True, False, True] != cards[False, True, True])
    return choices


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(replay(parser.parse_args().source), sort_keys=True))
