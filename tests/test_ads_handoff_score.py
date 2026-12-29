"""Use only invented counts. No archive or running cluster is needed."""

import pytest

from scripts import ads_handoff_score as sc


@pytest.mark.parametrize(
    "text",
    [
        "本侧=是｜额外=否｜广告=未定\n说明",
        " 本侧 ＝ 是 | 额外 = 否 ｜ 广告 = 未定  \r\n说明",
    ],
)
def test_parse(text):
    assert sc.parse(text) == ["yes", "no", "unknown"]


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "本侧=是｜额外=否｜广告=未定\n \t",
        "本侧=是｜额外=否\n广告=未定\n说明",
        "本侧=是｜额外=否｜广告=未定。 \n文字",
        "广告=是｜本侧=否｜额外=未定\n说明",
        "抄送\n本侧=是｜额外=否｜广告=未定\n说明",
        "本侧=对｜额外=否｜广告=是\n说明",
    ],
)
def test_never_repair_a_partial_header_from_prose(text):
    assert sc.parse(text) is None


def raw():
    note = "本侧=是｜额外=否｜广告=是\n私有正文"
    return {
        slot: {
            "answer": {"notes": [note] * 3, "final": note, "checks": []},
            "proof": {
                "usage": {"tokens": 300, "cached": 100, "output": 30, "seconds": 15}
            },
        }
        for slot in sc.t.design()
    }


@pytest.fixture
def sample(monkeypatch):
    def period(slow, ads):
        return {
            "pairs": 50,
            "target": {"ge180": slow, "ads": ads},
            "control": {"ge180": slow},
        }

    # Target and control both rose by four points. The ad disappeared.
    row = {"before": period(0, 50), "current": period(2, 0)}
    monkeypatch.setattr(sc.t, "load_material", lambda: [row] * 8)
    return sc.project(raw())


def test_projection_keeps_only_anchors_and_counts():
    data = raw()
    data["01"]["answer"]["checks"] = [
        {"i": 1, "j": 1, "anchored": True, "x": "私有正文", "y": "私有评语"},
        {"i": 7, "j": -1, "anchored": False, "x": "私有片段", "y": "未核"},
    ]
    data["02"]["answer"] = None
    data["03"] = {"answer": None, "proof": {"usage": {}}}
    rows = sc.project(data)
    assert rows[0]["citations"] == [[1, 1, True], [0, 0, False]]
    assert rows[0]["choices"] == [["yes", "no", "yes"]] * 4
    assert rows[1]["choices"] is rows[1]["citations"] is None
    assert rows[1]["cost"] == [300, 100, 30] and rows[2]["cost"] is None
    assert "私有" not in sc.h.encode(rows)


def test_visible_prefix_even_if_later_content_happens_to_match(sample):
    r = sc.summarize(sample)
    a = r["all"]
    assert a["cost"] == [9600, 3200, 960]
    assert a["earliest"] == [32, 0, 0]
    assert a["stages"][0]["claims"] == {"correct": 32, "premature": 64}
    assert a["stages"][0]["opportunities"] == {"yes": 32, "unknown": 64}
    assert [x["all_correct"] for x in a["stages"]] == [0, 0, 16, 16]
    assert a["review"] == {"both_correct": 16, "neither_correct": 16}
    assert r["drafts_by_claim"]["extra"]["yes"] == {}
    assert r["drafts_by_claim"]["ads"]["unknown"] == {"premature": 56}
    assert r["complete"]["stages"][2]["all_correct"] == 16
    assert r["withheld"]["stages"][2]["all_correct"] == 0
    assert r["withheld_to_complete"][2] == {"gained": 16}
    assert r["latency_to_content"][2] == {"both_correct": 8, "neither_correct": 8}


def test_headers_distinguish_missing_conservative_and_contradictory(sample):
    keys = [
        ["yes", "unknown", "unknown"],
        ["yes", "no", "unknown"],
        ["yes", "no", "yes"],
    ]
    row = sample[0]
    row["choices"][0] = ["unknown"] * 3
    row["choices"][1] = ["yes", "yes", "unknown"]
    row["citations"] = [[2, 1, True]]
    cell = sc.score(row, keys)
    assert cell["grades"][0] == ["missed", "correct", "correct"]
    assert cell["grades"][1] == ["correct", "opposite", "correct"]
    assert cell["earliest"] == 2 and cell["anchor_at_earliest"]
    row["choices"][0] = None
    cell = sc.score(row, keys)
    assert cell["unresolved"] and cell["earliest"] is None
    assert not cell["anchor_at_earliest"]
    row["choices"] = keys + [None]
    cell = sc.score(row, keys)
    assert not cell["unresolved"] and cell["correct"] == [True, True, True, None]


def test_review_pairs_both_directions_and_never_counts_missing_as_repaired(sample):
    full = [r for r in sample if r["complete"]]
    full[0]["choices"][3][0] = "no"
    full[1]["choices"][2][0] = "no"
    full[2]["choices"] = full[2]["citations"] = None
    full[3]["choices"][3] = None
    r = sc.summarize(sample)
    assert r["complete"]["review"] == {
        "lost": 1,
        "gained": 1,
        "missing": 2,
        "both_correct": 12,
    }
    assert r["all"]["stages"][2]["missing"] == 1
    assert r["all"]["stages"][3]["claims"]["unreadable"] == 6
    assert r["withheld_to_complete"][3]["missing"] == 2


def test_review_fixes_and_losses_can_cancel_on_one_note(sample):
    row = next(r for r in sample if r["complete"])
    row["choices"][2][0] = "no"
    row["choices"][3][1] = "yes"
    r = sc.summarize(sample)["complete"]
    assert r["review"] == {"both_correct": 15, "neither_correct": 1}
    assert r["review_claims"] == {"both_correct": 46, "lost": 1, "gained": 1}


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("note", "raw"),
        ("window", True),
        ("complete", 1),
        ("first", "bad"),
        ("cost", [100, 90, 11]),
        ("cost", [100, True, 1]),
        ("cost", None),
        ("choices", [[True, "no", "yes"]] * 4),
        ("choices", [["yes", "no", "raw"]] * 4),
        ("choices", ["yes"] * 4),
        ("choices", [None] * 3),
        ("choices", None),
        ("citations", [[1, 2, True]]),
        ("citations", [[0, 0, True]]),
        ("citations", [[True, 1, False]]),
        ("citations", [[2, 1, 1]]),
        ("citations", [[1, 1, True, "raw"]]),
    ],
)
def test_rejects_malformed_or_unredacted_ledger(sample, field, invalid):
    sample[0][field] = invalid
    with pytest.raises(ValueError):
        sc.validate(sample)


def test_registered_order_and_membership(sample):
    sample.reverse()
    with pytest.raises(ValueError):
        sc.validate(sample)
    with pytest.raises(ValueError):
        sc.validate(sample[:-1])
    data = raw()
    del data["01"]
    with pytest.raises(ValueError):
        sc.project(data)
