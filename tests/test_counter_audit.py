from scripts import counter_audit as a


def test_treat_absent_differently_from_zero_and_report_paired_times():
    p = {
        "trimmed": True,
        "issued": 1,
        "window": 15,
        "reported": 21,
        "size": dict.fromkeys("ABC", 10),
        "incomplete_full_rows": {"A": 1, "B": 1, "C": 3},
        "rows": [
            ["s", n, d, True, k, k, True]
            for n, d, k in [(0, 1, True), (None, None, True), (1, 2, False)]
        ],
    }
    counts = a.totals({"q-r1": {"pages": [p]}})
    assert counts["zero"] == counts["absent"] == counts["positive"] == 1
    assert counts["modes"]["A"]["kept"] == 2
    assert counts["modes"]["A"]["positive"] == 0
    assert counts["modes"]["C"]["positive"] == 1
    assert counts["times"] == [["q-r1", 1, 15, 21]]


def test_exact_reconstruction_from_frozen_counts():
    x = a.verified()
    counts = x["totals"]
    assert counts["rows"] == 1015 and counts["pages"] == 68
    assert counts["absent"] + counts["zero"] + counts["positive"] == counts["rows"]
    full = x["result"]["full"]
    assert full["target"]["n"] == 21 and full["reports"] == 42
    assert sum(full["states"].values()) == full["target"]["n"]
    for arm in "ABC":
        assert (
            full["target"][arm]["page_visible"] + full["other"][arm]["page_visible"]
            <= counts["modes"][arm]["positive"]
        )
        assert counts["modes"][arm]["length"] <= counts["modes"]["A"]["length"]
