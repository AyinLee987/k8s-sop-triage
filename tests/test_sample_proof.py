"""Prefix and page provenance for private, synthetic monitor matches."""

import copy
import json

import pytest
from test_failure_timing import ELAPSED, ok
from test_frontend_failures import SECRET, done
from test_sample_match import data, observe

from triage import remediate, sample_match
from triage.symptom_scope import MARKER


def other(i, ms):
    return done(i, **{ELAPSED: ms, "http.resp.status": 200})


def investigation(rows, *pages, show_median=True):
    # Use two polls so the reported window has a positive duration.
    stats, sample = observe([], rows)
    raw = data(stats, *pages)
    if not show_median:
        raw["messages"][0]["content"] = MARKER + remediate.describe(stats)
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(
        {"root_causes": [{"object": "frontend", "cause": SECRET}]}
    )
    return raw, sample


def parallel(raw):
    user, first, reply1, second, reply2, final = raw["messages"]
    first["tool_calls"].extend(second["tool_calls"])
    raw["messages"] = [user, first, reply2, reply1, final]


def proof(raw, sample):
    original = copy.deepcopy(raw)
    view = sample_match.diagnose(raw, sample)
    assert raw == original
    assert view["version"] == 3
    for sensitive in (SECRET, "frontend-abc", "2026-", "/cart", "http.req"):
        assert sensitive not in json.dumps(view["proof"], ensure_ascii=False)
    return view["proof"]


def checkpoint(turn, calls, essential):
    return {"turn": turn, "calls": calls, "essential": essential, "minimum": True}


def steps(result):
    return [
        (r["turn"], r["calls"], r["matched"], r["low"], r["high"], r["decision"])
        for r in result["rounds"]
    ]


def conflict_case(*, later=False):
    bad = other(6, 200)
    fast, neutral = ok(1, ms=100), ok(2, ms=250)
    rows = [fast, neutral, ok(3, ms=300), other(4, 50), other(5, 70), bad]
    pages = [[neutral, bad], [{**bad, ELAPSED: 201}]]
    if later:
        pages.append([fast])
    return investigation(rows, *pages)


def test_later_conflict_retracts_support_without_rewriting_the_earlier_prefix():
    raw, sample = conflict_case()
    result = proof(raw, sample)
    assert result["initial"] == {"low": 2, "high": 3, "decision": "unknown"}
    assert steps(result) == [(2, [1], 2, 2, 2, "no"), (3, [2], 1, 2, 3, "unknown")]
    assert result["first"] == checkpoint(2, [1], [1])
    assert result["final"] is None


def test_minimization_cannot_restore_a_retracted_row_by_dropping_the_conflict_page():
    result = proof(*conflict_case(later=True))
    assert result["first"] == checkpoint(2, [1], [1])
    assert steps(result)[-1] == (4, [3], 2, 2, 2, "no")
    assert result["final"] == checkpoint(4, [3], [3])


def test_simultaneous_pages_have_no_intermediate_proof_even_when_replies_are_reversed():
    raw, sample = conflict_case()
    parallel(raw)
    result = proof(raw, sample)
    assert steps(result) == [(2, [1, 2], 1, 2, 3, "unknown")]
    assert result["first"] is result["final"] is None


def test_repeat_page_can_be_the_only_shortest_set_but_not_essential():
    fast = [other(1, 50), other(2, 70), other(3, 100)]
    rows = [*fast, ok(4, ms=200), ok(5, ms=250), ok(6, ms=300)]
    raw, sample = investigation(rows, [fast[0]], [fast[1]], [fast[2]], fast)
    result = proof(raw, sample)
    assert [p["matched"] for p in sample_match.diagnose(raw, sample)["pages"]] == [1, 1, 1, 0]
    assert [(r["matched"], r["decision"]) for r in result["rounds"]] == [
        (1, "unknown"),
        (2, "unknown"),
        (3, "yes"),
        (3, "yes"),
    ]
    assert result["first"] == checkpoint(4, [1, 2, 3], [1, 2, 3])
    assert result["final"] == checkpoint(5, [4], [])


def test_two_shortest_sets_have_one_common_indispensable_page():
    fast = [other(1, 50), other(2, 70), other(3, 100)]
    rows = [*fast, ok(4, ms=200), ok(5, ms=250), ok(6, ms=300)]
    raw, sample = investigation(rows, fast[:2], [fast[2]], [*fast[:2], fast[1]])
    result = proof(raw, sample)
    assert result["first"] == checkpoint(3, [1, 2], [1, 2])
    assert result["final"] == checkpoint(4, [1, 2], [2])
    assert result["rounds"][-1]["matched"] == 3


@pytest.mark.parametrize("simultaneous", [False, True])
def test_actual_visibility_precedes_call_number_and_ties_use_lexicographic_minimum(simultaneous):
    fast, slow = ok(1, ms=100), other(6, 180)
    rows = [fast, ok(2, ms=250), ok(3, ms=300), other(4, 50), other(5, 70), slow]
    raw, sample = investigation(rows, [slow], [fast])
    raw["tool_calls"].reverse()
    if simultaneous:
        parallel(raw)
    result = proof(raw, sample)
    if simultaneous:
        assert steps(result) == [(2, [1, 2], 2, 2, 2, "no")]
        assert result["first"] == result["final"] == checkpoint(2, [1], [])
    else:
        assert steps(result) == [(2, [2], 1, 2, 2, "no"), (3, [1], 2, 2, 2, "no")]
        assert result["first"] == checkpoint(2, [2], [2])
        assert result["final"] == checkpoint(3, [1], [])


def test_hidden_checkout_median_cannot_supply_an_initial_decision():
    fast = ok(1, ms=50)
    rows = [fast, ok(2, ms=70), ok(3, ms=300), other(4, 100), other(5, 200), other(6, 250)]
    shown = proof(*investigation(rows, [fast]))
    assert shown["initial"] == {"low": 0, "high": 1, "decision": "no"}
    assert shown["first"] == checkpoint(1, [], [])
    assert shown["final"] == checkpoint(2, [], [])
    raw, sample = investigation(rows, [fast], show_median=False)
    assert raw["before"]["checkout_p50_ms"] == 70
    assert "下单请求耗时中位数" not in raw["messages"][0]["content"]
    hidden = proof(raw, sample)
    assert hidden["initial"] == {"low": 0, "high": 3, "decision": "unknown"}
    assert steps(hidden) == [(2, [1], 1, 0, 2, "no")]
    assert hidden["first"] == hidden["final"] == checkpoint(2, [1], [1])


def test_no_binary_proof_for_zero_slow_requests_or_an_untrusted_measurement():
    fast, slow = ok(1, ms=10), ok(2, ms=180)
    raw, sample = investigation([fast], [fast])
    assert "proof" not in sample_match.diagnose(raw, sample)
    raw, sample = investigation([fast, slow], [fast])
    assert proof(raw, sample)["first"] == checkpoint(1, [], [])
    raw["messages"].insert(0, raw["messages"][0])
    assert "proof" not in sample_match.diagnose(raw, sample)


def twins():
    page1 = [other(1, 200), other(2, 50)]
    page2 = [other(3, 200), other(4, 50)]
    common = [other(5, 70), ok(6, ms=100), ok(7, ms=250), ok(8, ms=300)]
    a, sample1 = investigation([*common, page1[0], page2[1]], page1, page2)
    b, sample2 = investigation([*common, page1[1], page2[0]], page1, page2)
    assert a == b
    return a, sample1, sample2


def v2(view):
    old = {**view, "version": 2}
    del old["proof"]
    return old


def test_identical_transcript_and_v2_aggregates_do_not_identify_the_first_sufficient_page(tmp_path):
    raw, early, late = twins()
    a, b = (sample_match.diagnose(raw, sample) for sample in (early, late))
    assert v2(a) == v2(b)
    assert a["proof"]["first"] == checkpoint(2, [1], [1])
    assert b["proof"]["first"] == checkpoint(3, [2], [2])
    path = sample_match.publish(tmp_path, raw, early) / "sample.json"
    original = path.read_bytes()
    assert sample_match.restore(tmp_path, raw) == {**a, "saved": True}
    with pytest.raises(FileExistsError):
        sample_match.publish(tmp_path, raw, late)
    assert path.read_bytes() == original
    assert sample_match.restore(tmp_path, raw)["reason"] == "ambiguous"


def test_v2_is_still_readable_without_fabricating_a_prefix_proof(tmp_path):
    raw, sample, _ = twins()
    path = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    old = v2(json.loads(path.read_bytes()))
    path.write_text(json.dumps(old), encoding="utf8")
    restored = sample_match.restore(tmp_path, raw)
    assert restored == {**old, "saved": True}
    assert "proof" not in restored
