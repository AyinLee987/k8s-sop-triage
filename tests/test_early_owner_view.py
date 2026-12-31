from scripts import early_owner_view as view


def test_paired_view_provenance_and_missing_record():
    rows = view.records()
    assert len(rows) == 10
    for row in rows:
        assert row["fast"] + row["slow"] + row["unknown"] == 12
        assert row["baselineFast"] == 12
        assert (row["A"] is None) == (row["scene"] == "H04" and row["rep"] == 1)
        if row["scene"] == "H02" and row["rep"] == 2:
            assert row["B"]["retract"] == [1] and row["initial"][0]["page"] == 112
        if row["scene"] == "FV07" and row["rep"] == 2:
            assert row["B"] == {"entries": [], "retract": []}


def test_offline_render():
    html = view.build()
    assert html == view.DOC.read_text(encoding="utf8")
    assert "<!--DATA-->" not in html and "https://" not in html
    assert "Pod 限流表" in html and "301 起是建连表" in html
