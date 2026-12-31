from scripts import cart_history as t


def test_swap():
    pages = t.pages()
    for left, right in t.PAIRS:
        for a, b in ((left, right), (right, left)):
            f, x = pages[a]["F"], pages[a]["X"]
            assert f["调用记录"] == x["调用记录"] == pages[a]["N"]["调用记录"]
            for i, r in enumerate(x[t.ROWS]):
                assert r == {**f[t.ROWS][i], t.VALUE: pages[b]["F"][t.ROWS][i][t.VALUE]}
                assert r["请求号"] != x["调用记录"]["请求号"]


def test_schedule():
    d, stage = t.verified()
    assert len(stage.prompts) == 48
    seen = {}
    for j, (k, a) in stage.jobs.items():
        pair = (k, a[0])
        assert pair not in seen or seen[pair] == stage.prompts[j]
        seen[pair] = stage.prompts[j]
    assert len(seen) == 24
    assert len(set(seen.values())) == 24
    assert all("初报" not in v for v in seen.values())
    assert d["seal"] == stage.seal()


def test_controls():
    d, _ = t.verified()
    assert d["rules"]["p052"] == {"F": ["inner", "outer"], "X": ["outer", "outer"]}
    assert sum(v["X"][0] != v["F"][0] for v in d["rules"].values()) == 6
    assert all(
        n > 0 for v in d["margin_ns"].values() for series in v.values() for n in series
    )
