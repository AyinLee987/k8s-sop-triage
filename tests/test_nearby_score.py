"""A wider range may find an earlier claim or select the wrong service."""

import pytest

from scripts import nearby_score as n


@pytest.mark.parametrize(
    "column,expected", [("same", 3), ("line", 2), ("previous", 2), ("fallback", 3)]
)
def test_fallback_does_not_short_circuit_a_later_literal_match(column, expected):
    parts = [
        (0, 1, "推荐服务慢。"),
        (0, 1, "最可能是网络等待。"),
        (0, 3, "也可能为推荐侧网络。"),
    ]
    row = n.features(parts, n.terms.SERVICE)
    assert n.predict(row, "network", "term")[column] == expected
    assert n.predict(row, "network", "stance") == {
        "same": 0,
        "fallback": 2,
        "line": 2,
        "previous": 2,
    }


def test_same_line_never_extends_into_another_message_or_backwards():
    pieces = [
        (1, 1, "推荐服务。"),
        (2, 1, "网络慢。"),
        (2, 2, "推荐服务。"),
        (0, 1, "网络慢。"),
        (0, 1, "推荐端。"),
        (0, 1, "等候。"),
        (0, 1, "网络慢。"),
    ]
    row = n.features(pieces, n.terms.SERVICE)
    assert n.predict(row, "network", "term") == {
        "same": 0,
        "fallback": 0,
        "line": 7,
        "previous": 0,
    }
    pieces = [(0, 1, "推荐。"), (0, 3, "判断为网络延迟。")]
    row = n.features(pieces, n.terms.SERVICE)
    assert n.predict(row, "network", "stance") == {
        "same": 0,
        "fallback": 2,
        "line": 0,
        "previous": 2,
    }


def test_candidates_remain_readable_but_not_assertions():
    row = n.features(
        [(0, 1, "目录端无法排除网络延迟。"), (0, 2, "商品目录应用等待或网络。")],
        n.CATALOG,
    )
    assert n.predict(row, "network", "term")["same"] == 1
    assert not any(n.predict(row, "network", "stance").values())
    row["network"]["stance"].append(99)
    with pytest.raises(ValueError):
        n.predict(row, "network", "stance")


def test_legacy_overlap_retains_the_uncertain_populations():
    rows = {}
    for i in range(24):
        rows[str(i)] = {
            "case": "FL04",
            "stance": "path" if i == 0 else "possible",
            "points": {"same": 0, "fallback": 1, "previous": 1, "line": 0},
            "overlap": {"same": 0, "fallback": 2, "previous": 2, "line": 0},
            "only_list": 0,
        }
    m = n.catalog(rows, "FL04")
    assert m["methods"]["previous"]["positive_both"] == ["0"]
    assert len(m["methods"]["fallback"]["new_burden"]) == 23
    ok = {
        "same": {"good": [1]},
        "previous": {"good": [1], "bad": list(range(5)), "new_opposite": []},
    }
    assert not n.retain(ok, {"FL04": m}, "previous")

    m["methods"]["previous"]["new_burden"] = []
    assert n.retain(ok, {"FL04": m}, "previous")
    ok["previous"]["new_opposite"].append("k")
    assert not n.retain(ok, {"FL04": m}, "previous")


def test_released_examples_separate_the_triggered_set_from_the_catalog_burden():
    d = n.verified()
    assert not any(v["retain"] for v in d.values())
    term = d["term"]
    assert [len(term["by_method"][k]["bad"]) for k in n.COLUMNS] == [4, 4, 4, 5]
    assert len(term["by_method"]["previous"]["good"]) == 6
    assert len(term["by_method"]["previous"]["opposite_absent"]) == 4
    assert term["current"]["318-H03-original-1"]["points"] == {
        "same": 106,
        "fallback": 106,
        "line": 75,
        "previous": 75,
    }
    assert term["back"]["FL04"]["methods"]["previous"]["new_burden"] == ["007"]
    assert term["back"]["FL09"]["methods"]["previous"]["new_burden"] == ["047"]
    stance = d["stance"]
    assert len(stance["by_method"]["line"]["bad"]) == 3
    assert stance["back"]["FL04"]["methods"]["line"]["selected"] == {"path": 4}
    assert stance["back"]["FL09"]["methods"]["line"]["selected"] == {}
    assert stance["back"]["FL04"]["methods"]["line"]["positive_both"] == ["040", "041"]
    assert [stance["archive"][k]["only_list"] for k in ("003", "023")] == [2, 2]
    assert sum(v["only_list"] for v in stance["archive"].values()) == 24
