"""Unknown matching predicates are used only by the independent synthetic oracle."""

from collections import Counter
from copy import deepcopy
from itertools import combinations_with_replacement, product
from types import SimpleNamespace

import pytest
from test_log_stages import ARGS

from triage import log_filter_counts as counts


def _line(kind, stamp):
    return SimpleNamespace(content=kind, timestamp_ms=stamp)


def _summary(logs, inc, exc):
    def hit(pattern, line):
        # No real regex is needed: X. and X are equivalent on these fixed strings.
        return pattern and pattern[0] in line.content

    selected = [line for line in logs if not inc or hit(inc, line)]
    text = [line for line in selected if not hit(exc, line)]
    live = [line for line in text if not line.timestamp_ms or 100 <= line.timestamp_ms <= 200]
    return live, len(logs) - len(selected), len(selected) - len(text), len(text) - len(live)


def test_contrasts_match_independent_execution_and_opaque_patterns_remain_uncompiled(monkeypatch):
    original = counts.re.compile

    def safe(pattern, *args, **kwargs):
        assert pattern not in ("X.", "Y.")
        return original(pattern, *args, **kwargs)

    monkeypatch.setattr(counts.re, "compile", safe)
    domain = [_line(*args) for args in product(("X!", "Y!", "X!Y!", "Z!"), (None, 50, 180))]
    methods = Counter()
    for inc, exc in product((None, "X", "X."), (None, "Y", "Y.")):
        params = {**ARGS, "limit": 1, "filter": inc, "exclude_filter": exc}
        for group in combinations_with_replacement(domain, 3):
            logs = list(group)
            live, removed, excluded, _ = _summary(logs, inc, exc)
            if live:
                continue
            value = counts.observe_empty(logs, params, (100, 200), ([], 0, False, False, removed, excluded))
            assert value is not None
            assert len(value["options"]) == 2 ** sum(bool(x) for x in (inc, exc))
            for contrast in value["options"]:
                methods[contrast.get("method", "direct")] += 1
                if contrast.get("method") == "withheld":
                    assert set(contrast) == {"clear", "method"}
                    continue
                clear = contrast["clear"]
                actual, _, _, missed = _summary(
                    logs, None if "filter" in clear else inc, None if "exclude_filter" in clear else exc
                )
                assert (contrast["eligible"], contrast["outside"], contrast["shown"]) == (
                    len(actual),
                    missed,
                    min(len(actual), 1),
                )
                assert contrast["bypassed"] == sum(r.timestamp_ms is None for r in actual)
                assert contrast["inside"] == len(actual) - contrast["bypassed"]
                assert contrast["unbounded"] == 0
    assert methods.keys() == {"direct", "literal", "baseline", "clock", "withheld"}


def test_only_opaque_surviving_predicate_is_withheld():
    params = {**ARGS, "filter": "X", "exclude_filter": "Y."}
    rows = [_line("X!Y!", 120), _line("other", 101)]
    result = ([], 0, False, False, 1, 1)
    before = deepcopy((rows, params, result))
    assert counts.observe(rows, params, (100, 200), result) is None
    data = counts.observe_empty(rows, params, (100, 200), result)
    assert [o.get("eligible") for o in data["options"]] == [0, None, 1, 2]
    assert before == (rows, params, result)


@pytest.mark.parametrize(
    "result",
    [
        ([], 1, False, False, 0, 0),
        ([], 0, True, False, 1, 0),
        ([], 0, False, True, 1, 0),
        ([], 0, False, False, -1, 0),
        ([], 0, False, False, 1, 1),
        ([], 0, False, False, 0, 0),
    ],
)
def test_no_guess_on_inconsistent_empty_receipts(result):
    params = {**ARGS, "filter": "X.", "exclude_filter": None}
    assert counts.observe_empty([_line("X!", 110)], params, (100, 200), result) is None


def test_unbounded_clock_requires_every_original_text_match_to_have_been_excluded():
    params = {**ARGS, "filter": "X.", "exclude_filter": None, "start_time": None}
    rows = [_line("Y!", None)]
    r = counts.observe_empty(rows, params, None, ([], 0, False, False, 1, 0))
    assert r["options"][1]["unbounded"] == r["options"][1]["eligible"] == 1
    assert counts.observe_empty(rows, params, None, ([], 0, False, False, 0, 0)) is None
