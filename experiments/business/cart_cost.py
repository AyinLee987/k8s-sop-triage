"""Count query arguments and complete Holmes replies for one cart target or a whole visible page."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from scripts import log_retained_repro as retained
from scripts import log_table_eval
from scripts import log_window_repro as pinned
from triage import cart_gap_coach, holmes_io
from triage.log_preview import split_output

from . import cart_filter as f
from . import cart_focus as trial
from . import upstream


def _longer_ids(lines):
    result = []
    for i, raw in enumerate(lines):
        k = i // 4 + 1
        old = f'"http.req.id":"example-{k}"'
        replacement = str(uuid5(NAMESPACE_URL, f"urn:cart:example:{k}"))
        f._require(raw.count(old) == 1)
        result.append(raw.replace(old, f'"http.req.id":"{replacement}"'))
    return result


def _meter(page, count):
    query, reply = trial._exchange(page, "second")
    args = query["tool_calls"][0]["function"]["arguments"]
    body, _ = split_output(page[1])
    a = count(args)
    r = count(reply["content"])
    return {
        "lookups": 1,
        "args": a,
        "reply": r,
        "total": a + r,
        "body_alone": count(body),
        "rows": len(page[2]),
    }


def _rollup():
    return {arm: Counter() for arm in trial._ARMS}


def _measure(api, lines, count):
    per_target, per_page = _rollup(), _rollup()
    page_count = targets = hint_page = hint_target = 0
    for _, order in trial._orders():
        rows = retained._parse(api, f._wire(lines, order), f._POD)
        before = retained._fields(rows)
        for selector in trial._SELECTORS:
            first = f._render(api, rows, order, selector, 3)
            history, choices = trial._freeze(first)
            hint = count(cart_gap_coach.describe(cart_gap_coach.advise(history)))
            hint_page += hint
            hint_target += hint * len(choices)
            page_count += 1
            targets += len(choices)
            shared = {}
            for line, draft in choices.items():
                done = first[2][line - 1]
                for arm, args in trial._actions(first[0], draft).items():
                    if arm in shared:
                        page, usage = shared[arm]
                        f._require(holmes_io._same_json(args, page[0]))
                    else:
                        positions = trial._eligible(arm, selector, done, False)
                        page = f._render_checked(api, rows, order, args, positions)
                        usage = _meter(page, count)
                        per_page[arm].update(usage)
                        if arm != "id":
                            shared[arm] = (page, usage)
                    score = trial._judge(page, history, line, done, False, arm)
                    per_target[arm].update(usage)
                    for measure in (per_target, per_page):
                        measure[arm]["target_recovered"] += score["target_recovered"]
        f._require(retained._fields(rows) == before)
    f._require(page_count == 32 and targets == 88)
    return {
        "pages": page_count,
        "targets": targets,
        "separate_targets": {k: dict(v) for k, v in per_target.items()},
        "shared_by_page": {k: dict(v) for k, v in per_page.items()},
        "optional_hint": {"separate_targets": hint_target, "shared_by_page": hint_page},
    }


def experiment(api, lines, count):
    f._check(lines)
    cached = lru_cache(maxsize=1024)(count)
    try:
        return {"short": _measure(api, lines, cached), "uuid": _measure(api, _longer_ids(lines), cached)}
    finally:
        cached.cache_clear()


def run(source, holmes, tokenizer, repeats):
    f._require(type(repeats) is int and 1 <= repeats <= 20)
    count = log_table_eval.local_tokenizer(tokenizer)
    api = pinned._load(holmes)
    report = experiment(api, f.capture(source), count)
    for _ in range(repeats - 1):
        f._require(holmes_io._same_json(report, experiment(api, f.capture(source), count)))
    return {
        "version": 1,
        "synthetic": True,
        "revision": upstream.REVISION,
        "holmes": pinned.SHA,
        "tokenizer": log_table_eval.TOKENIZER_SHA,
        "repeats": repeats,
        "profiles": report,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--holmes", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.holmes, args.tokenizer, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify cart token counts.\n")
    print(
        json.dumps(
            {
                mode: {arm: c["total"] for arm, c in counts.items()}
                for mode, counts in report["profiles"]["uuid"].items()
                if mode in ("separate_targets", "shared_by_page")
            }
        )
    )


if __name__ == "__main__":
    main()
