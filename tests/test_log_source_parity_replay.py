"""A count screen must not reject paired canonical inputs, even across a tail cut."""

from itertools import product

import log_source_parity_replay as lab
import pytest
from test_log_source_overlap_replay import _inputs


def page(n, omitted=0, counts=(0, 0, 0)):
    return {
        "available": n + omitted,
        "omitted": omitted,
        "total": n + omitted + sum(counts),
        "losses": dict(zip(("include", "exclude", "time"), counts, strict=True)),
    }


def test_all_short_millisecond_groups_with_limit():
    for n in range(1, 6):
        for raw in product("ab", repeat=n):
            for cuts in product((False, True), repeat=n - 1):
                output = []
                start = 0
                for end, split in enumerate((*cuts, True), 1):
                    if split:
                        output.extend(raw[start:end] * 2)
                        start = end
                for dropped in range(2 * n):
                    rest = output[dropped:]
                    assert lab.conflict(page(len(rest), dropped, (2, 4, 6)), rest) is None


@pytest.mark.parametrize(
    "losses,reason",
    [
        ((1, 0, 0), "total"),
        ((1, 1, 0), "include"),
        ((0, 1, 1), "exclude"),
        ((0, 0, 1), "total"),
    ],
)
def test_full_even_display_not_enough(losses, reason):
    assert lab.conflict(page(2, counts=losses), "aa") == reason


def test_hidden_budget_for_each_odd_text():
    assert lab.conflict(page(2, 1, (0, 0, 1)), "aa") == "time"
    assert lab.conflict(page(4), "aabb") is None
    assert lab.conflict(page(4), "abab") is None
    assert lab.conflict(page(4), "aabc") == "positions"
    assert lab.conflict(page(4, 2), "aabc") is None
    assert lab.conflict(page(3, 1), "abc") == "positions"
    assert lab.conflict(page(3, 1), "abb") is None
    with pytest.raises(ValueError):
        lab.conflict(page(2), "a")


@pytest.mark.parametrize(
    "text,signal",
    [
        ('{"level":"WARNING"}', True),
        ('{"severity":"error"}', True),
        ('{"http.resp.status":503}', True),
        ('{"level":"info","message":"panic"}', False),
        ('{"level":"warn","level":"info"}', False),
        ('{"http.resp.status":"503"}', False),
        ('{"http.resp.status":600}', False),
        ('{"nested":{"level":"warn"}}', False),
        ("500 error", False),
    ],
)
def test_repeated_structured_signal_separate_from_repeated_noise(text, signal):
    result = lab.inspect(*_inputs([text, text]))
    assert result["repeat_pages"] == result["adjacent_pairs"] == result["compatible"] == 1
    assert result["signal_pages"] == result["repeated_signal_pages"] == int(signal)
    assert result["compatible_repeat_signal"] == int(signal)


def test_alert_on_a_page_with_repeats_is_not_a_repeated_alert():
    result = lab.inspect(*_inputs(["x", "x", '{"level":"warn"}']))
    assert result["signal_pages"] and result["repeat_pages"]
    assert not result["repeated_signal_pages"]
    assert result["ruled_out_total"] == 1 and not result["compatible"]
