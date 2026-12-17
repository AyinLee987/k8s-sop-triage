"""Can a private receipt resolve a count ambiguity without implying individual order matches?"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import charge_capture_repro as capture
from scripts import log_delivery_repro as delivery
from scripts import series_window_repro as windows
from triage import holmes_io, series_receipt

_require = delivery._require


def _report(count):
    # Vary the printed list length. Its median is correct in every case.
    pending = windows._pending()
    report = json.loads(pending["content"])
    row = report["root_causes"][0]
    values = [100 + 5 * i for i in range(count)]
    row["cause"] = f"延迟 {values[0]}–{values[-1]}ms"
    row["explains"] = f"实测中位 {values[count // 2]}ms"
    row["evidence"] = [
        f"00:02–00:05 的 {count} 单，最后一次下游响应→payment 开始处理 为 " + "/".join(map(str, values)) + " ms"
    ]
    return {**pending, "content": json.dumps(report)}


def _groups():
    for n in (5, 7, 23):
        for limit in (1, 4, 8, 24, 80):
            # All three variants have the same hidden length and identical
            # visible suffix. Only the pre-limit count can distinguish them.
            yield (
                "hidden",
                n,
                limit,
                ["C" * i + "N" * (n + 1 - i) + "N" * (limit - 1) for i in (n - 1, n, n + 1)],
            )
        yield "complete", n, 80, ["C" * i + "N" * (n + 1 - i) for i in (n - 1, n, n + 1)]
        # The display cap hides a row. Counts can still decide the two extremes.
        yield "decisive", n, n + 1, ["N" * (n + 1), "N" + "C" * n]


def _prepare(api, checkout, kinds, limit):
    params = windows._params(windows._PAY, 0, 60_000, limit)
    previous = windows.stages.render_wire(api, params, windows._payment(kinds), clock=windows._Clock)
    return windows._history(previous, checkout)


def _compare(plain, observed, history, pending, case):
    snapshot = json.dumps([history, pending])
    options = {"start": windows._START, "end": windows._END}
    locked = []
    a = plain(case, **options)
    b = observed(
        case, **options, before=lambda req: locked.append(series_receipt.prepare(history, pending, req))
    )
    delivery._same(a, b)
    (binding,) = locked
    _require(binding)
    result = binding.review(history, pending, b.request, b.call, b.message, b.receipt)
    _require(result and holmes_io._same_json(json.loads(snapshot), [history, pending]))
    _require(result["endpoints"] == 1 and result["turn"] == 3 and result["basis"] == "root_causes.0.evidence.0")
    _require("synthetic" not in repr(result) + series_receipt.describe(result))
    return result, b, binding


def reproduce(source):
    api = windows.pinned._load(source)
    checkout = windows._checkout(api)
    plain, observed = capture._host(source, False), capture._host(source, True)
    stats = {}
    swaps = 0
    for family, n, cap, variants in _groups():
        pending = _report(n)
        prior = None
        first = None
        group = stats.setdefault(family, Counter())
        for kinds in variants:
            history = _prepare(api, checkout, kinds, cap)
            if prior is not None:
                _require(prior == history)
            prior = history
            review, delivered, binding = _compare(plain, observed, history, pending, (kinds, cap))
            truth = kinds.count("C")
            expected = "too_few" if truth < n else "check_links"
            _require(review["samples"] == n and review["shortfall"] == max(0, n - truth))
            _require(review["after_capture"] == expected)
            _require(review["page_only"] == ("clipped" if family == "hidden" else expected))
            group.update(cases=1, reads=delivered.reads)
            group["before_" + review["page_only"]] += 1
            group["after_" + review["after_capture"]] += 1
            if family == "hidden":
                if first:
                    _require(first.message == delivered.message)
                    _require(
                        binding.review(
                            history, pending, first.request, first.call, first.message, first.receipt
                        )
                        is None
                    )
                    swaps += 1
                first = delivered
    return {
        "sha": windows.pinned.SHA,
        "synthetic": True,
        "rejected_swaps": swaps,
        "families": {k: dict(v) for k, v in stats.items()},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = reproduce(args.source)
    except (ValueError, OSError, ImportError, TypeError, KeyError):
        parser.exit(2, "Could not reproduce the synthetic series review.\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
