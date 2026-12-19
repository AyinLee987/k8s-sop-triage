"""Actual footer advice, fixed input recovery and what can fit on screen."""

import itertools
import json
from pathlib import Path

import pytest
from test_log_stages import BAR, page

from triage import log_stages, log_suggestions


def _hinted(total=3, matched=3, excluded=0, **changes):
    params, body = page(
        total=total, matched=matched, excluded=excluded, **{"exclude_filter": None, **changes}
    )
    return params, body[: -len(BAR)] + "\n".join([*log_stages._hints(params, total), BAR])


def test_real_three_line_synthetic_example_and_counterfeit_hints():
    sample = json.loads(
        (Path(__file__).parents[1] / "examples/drift-window.json").read_text(encoding="utf-8")
    )
    req, reply = sample["messages"][1:3]
    p = json.loads(req["tool_calls"][0]["function"]["arguments"])
    result = log_suggestions.receipt(p, reply)
    assert (
        result["clear_include"]
        == result["clear_text"]
        == {"category": "none", "eligible": [0, 0], "shown": [0, 0]}
    )
    assert result["clear_time"]["eligible"] == [3, 3]
    for bad in [
        {"status": "success"},
        {"error": "failed"},
        {"name": "other"},
        {"tool_call_id": "other"},
        {"content": reply["content"].replace("all 3 available", "all 4 available")},
        {"content": reply["content"].replace("Try a broader", "Try another")},
        {"content": reply["content"].replace("00:01:00Z", "00:00:00Z")},
    ]:
        assert not log_suggestions.receipt(p, {**reply, **bad})


@pytest.mark.parametrize("keyword", ["private", "null", None])
def test_result_label_never_implies_a_visible_suggestion(keyword):
    p, text = page(total=3, matched=3, filter=keyword, exclude_filter=None)
    assert log_stages.parse_page(p, text)
    assert not log_suggestions.assess(p, text)
    assert not log_suggestions.assess(p, "Remove the filter\n" + text)
    args, full = _hinted(filter=keyword)
    assert log_suggestions.assess(args, full.replace("\n", "\r\n"))["suggestion"] == (
        "filter" if keyword else "time"
    )


def test_aliases_and_limited_display_keep_distinct_meanings():
    uncertain = log_suggestions.assess(*_hinted(matched=2, excluded=2, exclude_filter="skip"))
    assert uncertain["clear_include"]["eligible"] == [0, 1]
    assert uncertain["clear_text"]["eligible"] == [0, 3]
    assert uncertain["clear_text"]["category"] == "uncertain"
    for limit, kind in [(None, "all"), (3, "all"), (1, "display_limit")]:
        note = log_suggestions.assess(*_hinted(matched=0, start_time=None, limit=limit))
        assert note["clear_include"]["category"] == kind
        assert note["clear_include"]["eligible"] == [3, 3]
        assert "clear_time" not in note
    assert not log_suggestions.assess(*_hinted(0, 0))


def test_every_valid_two_row_truth_table_including_prior_exclusions_and_an_active_limit():
    # Brute force independent actual outcomes on exactly the same rows.
    for rows in itertools.product(list(itertools.product((False, True), repeat=3)), repeat=2):
        if any(inc and not exc and time for inc, exc, time in rows):
            continue
        m = sum(inc for inc, _, _ in rows)
        e = sum(inc and exc for inc, exc, _ in rows)
        note = log_suggestions.assess(*_hinted(2, m, e, exclude_filter="skip", limit=1))
        for key, outcome in {
            "clear_include": sum(not exc and time for _, exc, time in rows),
            "clear_text": sum(time for _, _, time in rows),
            "clear_time": sum(inc and not exc for inc, exc, _ in rows),
        }.items():
            lo, hi = note[key]["eligible"]
            assert lo <= outcome <= hi and note[key]["shown"] == [min(lo, 1), min(hi, 1)]


@pytest.mark.parametrize(
    "include,exclude", [("error", "ERROR"), ("error|DEAD", "err|dead|timeout"), ("ERROR", "err")]
)
def test_contradictory_counters_cannot_recommend_removing_time(include, exclude):
    # Both filters inspect the same content, ignoring case.
    assert log_suggestions.assess(*_hinted(1, 1, 0, filter=include, exclude_filter=exclude)) is None


def test_recover_all_after_dropping_include_when_exclusion_implies_inclusion():
    note = log_suggestions.assess(*_hinted(1, 0, 0, filter="err", exclude_filter="ERROR", start_time=None))
    assert note["clear_include"] == {"eligible": [1, 1], "shown": [1, 1], "category": "all"}
    opaque = log_suggestions.assess(*_hinted(1, 0, 0, filter="err", exclude_filter="^ERROR", start_time=None))
    assert opaque["clear_include"]["eligible"] == [0, 1]


@pytest.mark.parametrize("window", [False, True])
def test_two_row_literal_oracle_uses_real_strings(window):
    # Exhaustive row types for each pair in this small alphabet. Do not call
    # the production implication test to derive the expected bounds.
    def hit(pattern, content):
        return any(term.lower() in content.lower() for term in pattern.split("|"))

    words = ("a", "b", "A", "ab", "a|b", "ab|b")
    inputs = list(itertools.product(("", "A", "b", "ab", "ba"), (False, True) if window else (True,)))
    for inc, exc in itertools.product(words, repeat=2):
        possible = {}
        for pair in itertools.combinations_with_replacement(inputs, 2):
            rows = [(hit(inc, s), hit(exc, s), inside) for s, inside in pair]
            if any(i and not e and w for i, e, w in rows):
                continue
            counts = (sum(i for i, e, w in rows), sum(i and e for i, e, w in rows))
            possible.setdefault(counts, []).append(sum(not e and w for i, e, w in rows))
        for matched in range(3):
            for excluded in range(matched + 1):
                opts = possible.get((matched, excluded))
                note = log_suggestions.assess(
                    *_hinted(
                        2,
                        matched,
                        excluded,
                        filter=inc,
                        exclude_filter=exc,
                        start_time="-60" if window else None,
                        limit=1,
                    )
                )
                if not opts:
                    assert note is None
                    continue
                assert note["clear_include"]["eligible"] == [min(opts), max(opts)]
                assert note["clear_include"]["shown"] == [min(1, min(opts)), min(1, max(opts))]
