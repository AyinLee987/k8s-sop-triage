import pytest

from scripts import history_payment_score as a


def test_exact():
    text = "abc\n" * 34 + "无任何 RPC，只有本地组装\n无任何 RPC，只有本地组装"
    i = text.index("无任何 RPC")
    assert not a.exact(text, None)
    assert not a.exact(text, [i + 1, i + 10])
    assert not a.exact(text, [text.rindex("无任何 RPC"), len(text)])
    assert a.exact(text, [i - 1, i + 12])


def test_published_arms_and_distinct_missing_controls():
    summary, rows = a.evaluate(a.h.get(a.DOC))
    assert summary["valid"] == 32
    assert sum(row["quotes"] for row in rows.values()) == 407
    assert all(
        not row["uncited"] and row["root"]["payment"] == {"verify": 3}
        for row in rows.values()
    )
    assert [rows[arm, rep]["hit"] for arm in "NUP" for rep in (1, 2)] == [
        False,
        None,
        False,
        None,
        True,
        True,
    ]
    assert [rows["P", r]["root"]["target"] for r in (1, 2)] == [{"withdraw": 1}] * 2
    assert len(a.paired(a.h.get(a.DOC)["results"])) == 9


@pytest.fixture(scope="module")
def papers():
    return a.t.x.task.archive()


def fake(papers):
    out = {}
    for k, (s, _, _) in a.t.plan().items():
        out[k] = {
            "issue": "",
            "usage": [1, 1, 0],
            "marks": [["keep", []] for _ in papers[s]["list"]],
        }
    return out


def set_target(ledger, papers):
    k = next(
        k
        for k, (s, arm, rep) in a.t.plan().items()
        if arm == "N" and s == a.FOCUS[0] and rep == 1
    )
    p = papers[a.FOCUS[0]]
    text = p["body"]
    i = text.index("无任何 RPC")
    assert text.count(text[i : i + 10]) == 1
    ledger[k]["marks"][1] = ["verify", [[None, "0" * 16], [[i, i + 10], "1" * 16]]]
    return k


@pytest.mark.parametrize("kind,hit", [("possible", False), ("freight", True)])
def test_quotes(papers, kind, hit):
    ledger = fake(papers)
    set_target(ledger, papers)
    _, results = a.evaluate(
        {"read": {"0" * 16: "timing", "1" * 16: kind}, "results": ledger}
    )
    r = results["N", 1]
    assert not r["first"] and r["hit"] == hit and r["uncited"] == 1
    assert r["root"]["target"] == {"verify": 1}
    assert r["root"]["payment"] == {"keep": 3}
    assert r["root"]["shipping"] == {"keep": 1}
    assert len(a.paired(ledger)) == 12


def test_missing(papers):
    ledger = fake(papers)
    k = set_target(ledger, papers)
    ledger[k] = {"issue": "exit", "marks": None, "usage": None}
    _, r = a.evaluate({"read": {}, "results": ledger})
    assert r["N", 1]["hit"] is None and r["N", 1]["root"]["target"] == {"invalid": 1}
    assert len(a.paired(ledger)) == 11
    first = dict(list(ledger.items())[:2])
    _, r = a.evaluate({"read": {}, "results": first})
    assert r["P", 2]["root"]["target"] == {"absent": 1}
    assert not a.paired(first)
    del ledger["001"]
    with pytest.raises(ValueError):
        a.evaluate({"read": {}, "results": ledger})
