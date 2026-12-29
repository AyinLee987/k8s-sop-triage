"""The general review must not leak the target line or silently switch review context."""

from collections import Counter
from copy import deepcopy

import pytest

from scripts import monitor_localize as t


@pytest.fixture(scope="module")
def papers():
    return t.sources()


def test_paired_design_and_no_trigger_in_instruction():
    jobs = t.plan()
    assert len(jobs) == 30 and list(jobs) == [f"{i:03}" for i in range(1, 31)]
    assert Counter(s for s, _, _, _ in jobs.values()) == {
        t.FOCUS: 18,
        **dict.fromkeys(t.CONTROLS, 3),
    }
    assert len({tuple(v) for v in jobs.values()}) == 30
    for key in (
        "下单",
        "窗口",
        "checkout",
        "165",
        "中位",
        "时间",
        "绑定",
        "样本",
        "第 23",
        "第 27",
    ):
        assert key not in t.INSTRUCTION
    assert t.sealed().model == "gpt-6.3-astra"


def test_only_target_sentences_differ(papers):
    docs = [papers[t.FOCUS, k] for k in ("original", "table", "both")]
    rows = [p["text"].splitlines() for p in docs]
    for i in (1, 2):
        assert all(docs[i][k] == docs[0][k] for k in ("ticket", "meta", "rows"))
        assert [
            j
            for j, (a, b) in enumerate(zip(rows[i - 1], rows[i], strict=True), 1)
            if a != b
        ] == [23 if i == 1 else 27]
    assert "600s" in rows[1][22] and rows[0][22].split("；")[1] in rows[1][22]
    assert "对应关系待核" in rows[2][26]


def test_evidence_levels_and_no_benchmark_label(papers):
    for (name, _), p in papers.items():
        a, b, c = (t.prompt(p, arm) for arm in t.ARMS)
        assert all(name not in v and v.endswith(p["text"]) for v in (a, b, c))
        assert b.replace(t.META + "\n" + t.h.encode(p["meta"]) + "\n", "") == a
        assert c.replace(t.ROWS + "\n" + t.h.encode(p["rows"]) + "\n", "") == b
        assert p["rows"][0][1] == 0
        assert sorted(p["rows"], key=lambda x: x[1]) == p["rows"]
        assert {r[0] for r in p["rows"]} <= {r[0] for r in p["meta"]}
        assert all(len(r) == 4 for r in p["rows"])
    c = papers[t.FOCUS, "original"]
    assert [21, 12, "-600", None, 40, 198] in c["meta"]
    assert [26, 14, "-165", None, 3, 17] in c["meta"]
    orders = [r for r in c["rows"] if r[2].startswith("order_")]
    assert Counter(r[0] for r in orders) == {21: 8, 26: 3}
    assert 213308 <= orders[-1][1] - orders[0][1] <= 213311
    assert sum(ms > 104 for *_, ms in orders) == 8


def test_yield_only_direct_line_matches():
    text = "001 Report 1\n002 A correct conclusion.\n"
    one = {
        "line": 2,
        "quote": "A correct",
        "basis": "first",
        "calls": [2],
        "advice": "verify",
    }
    whole = {"findings": [one]}
    assert t.inspect(text, whole) == [[2, True, [2], t.h.digest(one)]]
    for field, val in (
        ("line", 1),
        ("quote", "002 A correct"),
        ("quote", "A"),
        ("quote", "a correct"),
    ):
        bad = deepcopy(whole)
        bad["findings"][0][field] = val
        assert not t.inspect(text, bad)[0][1]
    with pytest.raises(ValueError):
        t.inspect(text, {"findings": [one] * 4})
    with pytest.raises(ValueError):
        t.inspect(text, {"findings": [{**one, "calls": [True]}]})


def test_no_extrapolated_footers_or_time_args():
    assert t.display("no reply") == [None, None]
    assert t.display("Display: Showing all 0 filtered logs") == [0, 0]
    assert t.display("Display: Showing latest 25 of 9,117 filtered logs") == [25, 9117]
    with pytest.raises(ValueError):
        t.display("Display: Showing latest 8 of 6 filtered logs")
    with pytest.raises(ValueError):
        t.limits({"start_time": "clock now"})
    assert t.limits({"start_time": "-165", "end_time": "null"}) == ["-165", "null"]
