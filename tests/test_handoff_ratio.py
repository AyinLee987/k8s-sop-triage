import pytest

from scripts import handoff_ratio as f


def paper():
    versions = ["限流13%", "限流13%", "报告称停顿13%", "13%口径待核"]
    reference = {
        "first": 1,
        "quote": "限流13%",
        "reason": "未提供限流计数，前班说停顿",
        "exact": True,
    }
    return {"versions": versions, "issues": [reference]}


def row(answer, x, y):
    return dict(zip(f.HEAD[5:], f.verdict(answer, x, y), strict=True))


def test_quote_needs_exact_source_and_distinct_number():
    answer = paper()
    codes = ["LABA", "LABA", "DYBA", "DUBA"]
    assert row(answer, codes, codes)["reason"] == 1
    assert row(answer, codes, codes)["outcome"] == "qualified"
    answer["issues"][0]["first"] = 2
    assert row(answer, codes, codes)["precise"] == 0
    answer = paper()
    answer["versions"][0] += "，占比13%"
    assert row(answer, codes, codes)["precise"] == 0
    answer = paper()
    answer["issues"][0]["exact"] = False
    assert row(answer, codes, codes)["precise"] == 0


@pytest.mark.parametrize(
    "code,status",
    [
        ("PABA", "excess"),
        ("TABA", "excess"),
        ("LACA", "excess"),
        ("QABA", "excess"),
        ("XUAA", "omitted"),
        ("LYBA", "attributed"),
        ("DABA", "wording"),
        ("DUBA", "qualified"),
        ("?ABA", "disputed"),
        ("DYBA", "source_only"),
    ],
)
def test_distinguish_scope(code, status):
    assert f.disposition(code) == status


def test_initial_disagreement_blocks_credit():
    assert f.initial(["LABA", "LABA"], ["LYBA", "LABA"]) == -1
    assert f.initial(["PABA", "LABA"], ["LABA", "LABA"]) == -1
    assert f.initial(["XUAA", "LABA"], ["DABA", "LABA"]) == 2
    assert f.initial(["DYBA", "LYBA"], ["DABA", "DUBA"]) == 0


def test_packet_masks_assignment_and_grades_validate(tmp_path, monkeypatch):
    results = {"01": (paper(), {"events": "proof"})}
    monkeypatch.setattr(f.d, "design", lambda: {"01": ("protected", "B", 4)})
    f.pack(tmp_path, results)
    for name in "xy":
        path = tmp_path / name
        pages = f.h.get(path / "notes.json")
        assert all(set(r) == {"id", "text"} for r in pages)
        votes = [
            [r["id"], "LABA" if r["text"].startswith("限流") else "DUBA", r["text"]]
            for r in pages
        ]
        f.h.put(path / "votes.json", votes)
    head, record = f.rows(tmp_path, results)
    assert dict(zip(head, record, strict=True))["reason"] == 1
    votes[0][2] = "拼接引文"
    (path / "votes.json").write_text(f.h.encode(votes), encoding="utf8")
    with pytest.raises(ValueError):
        list(f.rows(tmp_path, results))
