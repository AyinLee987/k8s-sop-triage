"""The decision is carried by one filtered count. Match counts alone cannot resolve it."""

import json
import re
from copy import deepcopy

import pytest
from test_log_rotation_repro import _api

from scripts import slow_window_handoff as lab


def _pages():
    calls = []

    def mimic(result, _):
        result.data = result.data.replace("Matched:", "     → Matched:")

    api = _api(calls, mutate=mimic)
    pages = {}
    for key in lab.CASES:
        views = lab._make(key)
        pages[key] = {
            n: lab._read(api, views[lab.PODS[i]], lab.PODS[i], slow)
            for n, (i, slow) in enumerate(lab.ORDER, 1)
        }
    assert len(calls) == 24
    return pages


def test_raw_and_filtered_controls_are_fully_crossed():
    rules = set()
    for key, (n, m) in lab.CASES.items():
        truth, naive = lab.decision(lab.truth(key)), lab.decision(lab.truth(key, timed=False))
        assert truth == (n, 200, n > 10) and naive == (m, 240, m > 12)
        rules.add((truth[2], naive[2]))
        all_rows = [r for view in lab._make(key).values() for r in view.requests]
        assert len({json.loads(r.text)["http.req.id"] for r in all_rows}) == 240
        for line in all_rows:
            assert line.at > 0 and abs(line.at - lab.END) >= 1000
            assert bool(re.search(lab.SLOW, line.text)) == (line.ms >= 180)
    assert len(rules) == 4


def test_only_one_column_of_one_reply_changes():
    pages = _pages()
    lab._check_diffs(pages)
    for n in range(1, 7):
        bad = deepcopy(pages)
        bad["A"][n] = "new sample\n" + bad["A"][n]
        with pytest.raises(ValueError):
            lab._check_diffs(bad)


def test_ordinary_review_and_explanation_differ_only_in_one_sentence():
    assert lab.arms() == {"A": 1, "B": 2, "C": 2, "D": 1}
    assert "Matched" not in lab.HANDOFF + lab.DECIDE + lab.REVIEW
    assert "Display" not in lab.HANDOFF + lab.DECIDE + lab.REVIEW
    extra, shared = lab.EXPLAIN.split("\n\n")
    assert lab.REVIEW == shared
    assert not any(c.isdigit() or c == "#" for c in extra)
    assert not any(p in extra for p in lab.PODS)
    assert lab.hashes({"review": shared, "next": lab.DECIDE, "explain": lab.EXPLAIN}) == {
        k: v for k, v in lab.FROZEN.items() if k not in lab.CASES
    }


@pytest.mark.parametrize("bad", ["params", "page", "label", "match_count"])
def test_no_relabelled_or_stale_observation(bad):
    def replace(result, _):
        if bad == "params":
            result.params["pod_name"] = "other"
        if bad == "page":
            result.data = result.data.replace("synthetic-", "changed-")
        if bad == "label":
            result.data = result.data.replace("Display:", "shown")
        if bad == "match_count":
            result.data = result.data.replace("Matched: ", "Matched: 999")

    with pytest.raises(ValueError):
        lab._read(_api([], mutate=replace), lab._make("A")[lab.PODS[0]], lab.PODS[0], True)
