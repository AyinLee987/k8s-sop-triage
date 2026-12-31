from collections import Counter

import pytest

from scripts import startup_review as t


def test_freeze_and_schedule():
    d = t.verified()
    pages = d["pages"]
    assert t.schedule(dict(reversed(list(pages.items())))) == d["jobs"]
    assert len(d["jobs"]) == 168
    assert Counter(p["group"] for p in pages.values()) == {"T": 25, "M": 16, "Q": 7}
    jobs = list(d["jobs"].values())
    for i in range(0, len(jobs), 4):
        part = jobs[i : i + 4]
        assert len({k for k, _ in part}) == 1
        assert sorted(a for _, a in part) == list("ABCD")
    for g in "TMQ":
        for i in range(4):
            count = Counter(a for k, a in jobs[i::4] if k.endswith(g))
            assert max(count.values()) - min(count.values()) <= 1


def test_matching_and_missing():
    def window(n, m):
        return [None, [n, 0, 0], [m, 0, 0], None]

    tables = {"full": window(6, 7), "empty": window(0, 7), "weak": window(6, 7)}
    tables["weak"][1][2] = 1
    item = {"choices": {"main": "full"}, "windows": tables}
    assert t.select(item) == ("full", None)
    tables.update(b=window(6, 5), a=window(5, 8), c=window(6, 3))
    assert t.select(item) == ("full", "a")
    item["choices"]["main"] = None
    assert t.select(item) == (None, None)


def test_omit_only_unavailable():
    p = {"group": "T", "real": "srv", "swap": None}
    jobs = t.schedule({"x": p, "y": {**p, "real": None}})
    assert sorted(jobs.values()) == [["x", a] for a in "ABD"]


@pytest.mark.parametrize("q", [False, True])
def test_counterfactual_changes_only_the_cue(q):
    paper = {"service": "cart", "trace": [1, 3, 8]}
    a = t.prompt(paper, None, q)
    b = t.prompt(paper, "mail", q)
    assert a.replace('"启动服务":null', '"启动服务":"mail"') == b
    assert a.endswith('"启动服务":null}')
    assert paper == {"service": "cart", "trace": [1, 3, 8]}
    with pytest.raises((ValueError, AssertionError, RuntimeError)):
        t.prompt({"service": "q058"}, None, q)
