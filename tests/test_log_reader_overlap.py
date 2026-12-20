"""Per-query matching has stricter requirements than knowing whether a read succeeded."""

from collections import Counter
from copy import copy
from itertools import product
from types import SimpleNamespace as Row

import pytest
from test_log_observer import fetch_pod_logs, sample
from test_log_stages import POD, page

from triage import log_observer
from triage import log_reader_overlap as overlap
from triage import log_source_capture as capture

_BASE = {"check": "sources", "current": "read", "previous": "read"}


def saved(rows, flag):
    return overlap.snapshot(Row(logs=rows), ("read", len(rows), False, 0), POD, previous=flag)


def row(stamp=348971, text="private"):
    return Row(timestamp_ms=stamp, container=POD + "/server", content=text)


def test_independent_multisets_before_filter_and_after_limit():
    values = [(348971, "private"), (348972, "private"), (348971, "Private")]
    samples = ("", "0", "1", "2", "00", "010", "211", "20012")
    for left, right in product(samples, repeat=2):
        previous, default = ([row(*values[int(k)]) for k in side] for side in (left, right))
        rows = sorted(previous + default, key=lambda r: r.timestamp_ms)
        groups = [saved(default, False), saved(previous, True)]
        pairs = (Counter(left) & Counter(right)).total()
        for cap in range(len(rows) + 1):
            shown = rows[len(rows) - cap :]
            counts = [
                Counter((v.timestamp_ms, v.content) for v in part if any(v is s for s in shown))
                for part in (previous, default)
            ]
            visible = (counts[0] & counts[1]).total()
            expected = {"pairs": pairs, "shown_pairs": visible} if pairs else None
            assert overlap.measure(groups, rows, shown) == expected
            assert overlap.measure(groups[::-1], rows, shown) == expected


@pytest.mark.parametrize(
    "bad", ["replaced", "repeated", "moved", "mutated", "label", "swap", "flag", "alias", "missing"]
)
def test_no_match_claim_without_exact_provenance(bad):
    a, b = row(), row()
    if bad == "alias":
        b = a
    groups = [saved([a], True), saved([b], False)]
    shown = rows = [a, b]
    if bad == "replaced":
        shown = [a, copy(b)]
    if bad == "repeated":
        shown = [a, a]
    if bad == "moved":
        shown = [b, a]
    if bad == "mutated":
        a.content = b.content = "new"
    if bad == "label":
        b.container = "other/server"
    if bad == "swap":
        rows = shown = [b, a]
    if bad == "flag":
        groups[0] = saved([a], 1)
    if bad == "missing":
        groups.pop()
    assert overlap.measure(groups, rows, shown) is None


@pytest.mark.parametrize("bad", [None, "server", "other/server", 0, -1, True, 34.8971, "huge", "ok"])
def test_source_success_survives_untrusted_clocks_and_unqualified_labels(bad):
    tool, p, sources = sample()
    p.args, p.result.data = page(total=2, matched=0, excluded=0)
    p.result.params = p.args.copy()
    p.model_dump = p.args.copy
    for src in sources.values():
        item = row()
        if bad == "huge":
            item.content *= 3000
        elif bad in ("server", "other/server"):
            item.container = bad
        elif bad != "ok":
            item.timestamp_ms = bad
        src.logs = [item]
    result, note = log_observer.profile(fetch_pod_logs, tool, p, source_status=True)
    assert p.calls == 1 and result is p.result and tool._fetch_kubectl_logs.call_count == 2
    if bad == "other/server":
        assert note is None
        return
    if bad == "ok":
        assert note == {**_BASE, "overlap": {"pairs": 1, "shown_pairs": 0}}
        text = capture.describe(note)
        assert "筛选前有 1 对，本页有 0 对" in text and "不能据此直接去重" in text
    else:
        assert note == _BASE
    text = capture.describe(note)
    assert "当前" not in text and "默认" in text and "348971" not in text and "private" not in text


@pytest.mark.parametrize("pairs,shown", [(True, 1), (1, False), (0, 0), (1, -1), (2, 3), (25001, 0)])
def test_invalid_extra_cannot_render(pairs, shown):
    with pytest.raises(ValueError):
        capture.describe({**_BASE, "overlap": {"pairs": pairs, "shown_pairs": shown}})
    with pytest.raises(ValueError):
        capture.describe({**_BASE, "previous": "failed", "overlap": {"pairs": 1, "shown_pairs": 0}})
