"""A hidden completion is a new finding only when it is absent from every retained tail."""

import json

import pytest
from test_log_funnel import page
from test_log_handoff_pages import record
from test_visible_failures import CODE, pair

from experiments.log_sample import reduced as r

LOW = '{"level":"info"}'
WARN = '{"severity":"WARNING"}'


def done(request="private-id", status=503, level="info"):
    return json.dumps(pair(request, **{CODE: status, "severity": level})[1])


def fixture(*prefix, tail=(), target=1):
    visible = tuple(tail) + (LOW,) * (r.TAIL - len(tail))
    return r._Page("frontend-secret", target, prefix + visible)


def test_one_better_and_one_worse_with_same_level_and_size_inputs():
    good = r.evaluate([fixture(LOW, LOW, LOW), fixture(WARN, done())])
    bad = r.evaluate([fixture(LOW, LOW, done()), fixture(WARN, LOW)])
    assert good["severity"] == {"choices": 1, "hit": "1", "lines": "2"}
    assert bad["severity"] == {"choices": 1, "hit": "0", "lines": "2"}
    assert good["size"]["hit"] == "0" and bad["size"]["hit"] == "1"
    for row in (good, bad):
        assert row["random"] == {"choices": 2, "hit": "1/2", "lines": "5/2"}
        assert row["changed"] and row["oracle"] and row["new_5xx"] == 1
        for token in ("private", "frontend", "http.req", "2026-", "503"):
            assert token not in json.dumps(row)
    combined = r.summarize(dict(x, skipped=0) for x in (good, bad, r.evaluate([])))
    assert (combined["better"], combined["same"], combined["worse"]) == (1, 1, 1)
    assert combined["empty"] == 1 and combined["runs"] == 3


def test_unknown_among_candidates_uses_baseline_and_short_pages_do_not_block():
    result = r.evaluate([fixture("?", LOW), fixture(done(level="warn"))])
    assert result["unknown"] == 1 and result["size"] == result["severity"]
    assert result["severity"]["hit"] == "0"
    result = r.evaluate([fixture(LOW, LOW), fixture(done(level="warn")), fixture(tail=["?"])])
    assert result["unknown"] == 0 and result["severity"]["hit"] == "1"


def test_ties_preserve_occurrences_but_one_request_is_counted_once():
    result = r.evaluate([fixture(done()), fixture(done()), fixture(LOW)])
    assert result["new_5xx"] == 1 and result["hit_pages"] == 2
    assert result["severity"] == result["size"] == {"choices": 3, "hit": "2/3", "lines": "1"}
    for pages in (
        [fixture(done(), tail=[done()])],
        [fixture(done()), fixture(tail=[done()])],
        [fixture(done()), r._Page("frontend-secret", 1, (done(),))],
    ):
        row = r.evaluate(pages)
        assert row["seen_5xx"] == 1 and row["oracle"] == row["new_5xx"] == 0


@pytest.mark.parametrize(
    "conflict",
    [
        fixture(done(status=200)),
        fixture(done(), target=2),
        fixture(done().replace('"request complete"', '"request complete","message":"other"')),
    ],
)
def test_conflicts_across_pages_veto_without_reassigning_the_choice(conflict):
    result = r.evaluate([fixture(done()), conflict])
    assert result["conflicts"] == 1 and not result["oracle"]


@pytest.mark.parametrize("status", [500.0, 600, False, "500 ", 499, None])
def test_status_is_strict_and_error_text_is_never_a_completion(status):
    failed = pair()[0]
    result = r.evaluate([fixture(done(status=status), json.dumps(failed), done("", 500))])
    assert result["alert"] == 1 and result["oracle"] == 0
    assert r.evaluate([fixture(done(status="500"))])["oracle"] == 1


def test_rank_sees_only_lengths_and_tristate_hints():
    assert r.rank([4, 3, 3], [False, True, True]) == {"random": (0, 1, 2), "size": (0,), "severity": (1, 2)}
    assert r.rank([3, 3, 3], [False, True, None])["severity"] == (0, 1, 2)
    for sizes, hints in (([2], [1]), ([False], [None]), ([-1], [True]), ([1], [])):
        with pytest.raises(ValueError):
            r.rank(sizes, hints)


def test_verified_visible_page_only_never_fill_original_omissions():
    args, text = page(limit=11, include=None, exclude=None, excluded=0, total=1200)
    text = "\n".join([done(level="warn"), *([LOW] * 10), *text.splitlines()[11:]])
    raw = record(("success", (args, text)))
    result = r.replay(raw)
    assert result["new_5xx"] == 1 and result["pages"] == result["candidates"] == 1
    assert result["severity"]["lines"] == "1"
    raw["tool_calls"][0]["result"]["data"] += "changed"
    assert r.replay(raw)["candidates"] == 0
    raw["num_compactions"] = 1
    with pytest.raises(ValueError):
        r.replay(raw)
