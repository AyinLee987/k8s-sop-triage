import pytest

from scripts import counter_pages as m


def test_split_through_first_five_cells_loses_the_counter_not_the_whole_row():
    row = "| cartservice | 80 | 2 | 2 | 50%（1/2） | 0% | x | x | x | x |"
    h = m.HEADER
    assert not m.remains([h, row[:29], row[29:]], row)
    assert m.remains([h, row[:-10]], row)
    assert not m.remains([row], row)
    assert not m.remains([h, row.replace("cartservice", "checkoutservice")], row)
    assert m.remains([h, "| cartservice | 50%（1/2） |"], row, True)
    assert not m.remains([h, "| cartservice | 50%（2/4） |"], row, True)


def test_variants_preserve_input_order_and_measurement_metadata(monkeypatch):
    header = (
        "| Pod | age | use | limit | "
        + m.HEADER
        + " | since | mem | rate | drop | err |"
    )
    stub = ["命名空间 boutique 各 Pod 的资源指标", "", header, "|---" * 10 + "|"]
    lines = [
        f"| cartservice-{i} | x | x | x | {cell} | 8 | m | r | d | e |"
        for i, cell in enumerate(
            ["-", "0%（0/10）", "33%（1/3）", "25%（1/4）", "0%（0/1）", "-"]
        )
    ]
    page = "\n".join([*stub, *lines, "说明：窗口 = 最近约 21 秒；"])
    assert m.variants(page, 21) == {k: [page] for k in "ABC"}
    monkeypatch.setattr(m.inp, "LIMIT", 300)
    modes = m.variants(page, 21)
    assert all(sum(map(len, v)) <= 300 for v in modes.values())
    assert lines[0] in modes["B"][0] and lines[-1] not in modes["B"][0]
    assert modes["C"][0].startswith(stub[0] + " · 原表说明约21秒")
    assert all(m.remains(modes["C"], row, True) for row in lines)
    assert m.SKIP in modes["B"][0]
    assert m.fit("h", ["toolongtoretain", "a"], len(m.SKIP) + 2) == ("h\n" + m.SKIP, 0)


def test_no_invented_or_mismatched_readings():
    assert m.reading("-") == (None, None)
    assert m.reading("0%（0/20）") == (0, 20)
    assert m.reading("1%(1/100)") == (1, 100)
    for text in ["0%(0/0)", "50%(2/3)", "50%", "7"]:
        with pytest.raises(ValueError):
            m.reading(text)


def test_every_original_page_and_window_preserved():
    d = m.verified()
    pages = [p for x in d.values() for p in x["pages"]]
    assert len(d) == 42 and len(pages) == 68
    assert sum(len(p["rows"]) for p in pages) == 1015
    assert sum(p["window"] != p["reported"] for p in pages) == 6
    for p in pages:
        assert p["size"]["A"] == max(p["size"].values()) <= 1600
        assert all(not any(r[4:]) or r[3] for r in p["rows"])
