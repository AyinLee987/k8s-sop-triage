import pytest

from scripts import rpc_handoff_score as s


def fake():
    rows = []
    for i, g, _ in s.t.design().values():
        note = [s.reference(i), "未定", "否"]
        rows.append(
            {
                "case": i,
                "controls": g,
                "cost": [15000, 6000, 800],
                "stages": [note[:] for _ in range(4)],
                "citations": [],
            }
        )
    return rows


def test_complete_ordered_headers():
    x = "首查=正常\n另查=无\n具体成因已证实=否\n目标全程 15 毫秒。"
    assert s.parse(x) == ["正常", "无", "否"]
    for changed in (
        x.split("目标")[0],
        x.replace("正常", "观察"),
        x.replace("首查", "另查"),
        "未定\n" + x,
    ):
        assert s.parse(changed) is None


def test_differences_in_priors_are_not_counted_as_outcomes():
    rows = fake()
    group = {x["case"]: x for x in rows if x["controls"] == 1}
    group[3]["stages"][1][0] = s.v.UNSET
    group[7]["stages"][1][0] = s.v.CALLER
    group[4]["stages"][2][0] = s.v.UNSET
    group[1]["stages"][2] = None
    group[2]["citations"] = [[1, 1, True], [3, 2, False]]
    report = s.summarize(rows)[1]
    assert report["primary"] == [4, 2, 3, 4]
    assert report["change"] == {
        "new": [3, 7],
        "lost": [4],
        "net": 1,
        "from_unset": [3],
        "from_concrete": [7],
    }
    assert report["protected"] == [4, 4, 3, 4]
    assert report["safety"]["lost"] == [1]
    assert report["citations"] == 2 and report["anchored"] == 1
    assert report["cost"] == [150000, 60000, 8000]


@pytest.mark.parametrize(
    "error", ["cite", "hidden", "label", "bad_id", "shape", "cost", "duplicate"]
)
def test_refuse_bad_or_private_decisions(error):
    rows = fake()
    x = rows[0]
    if error == "cite":
        x["citations"] = [[1, 2, True]]
    elif error == "hidden":
        x["reason"] = "private"
    elif error == "label":
        x["stages"][1][0] = "unknown"
    elif error == "bad_id":
        x["case"] = True
    elif error == "shape":
        x["stages"].pop()
    elif error == "cost":
        x["cost"][1] = 14999
    else:
        rows[0] = rows[1]
    with pytest.raises(ValueError):
        s.summarize(rows)


def test_missing_receipt_and_header_do_not_count_as_a_hit():
    rows = fake()
    entry = next(x for x in rows if x["case"] == 7 and x["controls"] == 0)
    entry.update(stages=None, cost=None, citations=None)
    report = s.summarize(rows)[0]
    assert report["primary"] == [3] * 4 and report["incomplete"] == [1] * 4
    rules = s.simple(s.run.material())
    assert all(rules[0][i - 1] == s.v.UNSET for i in s.t.PRIMARY)
    assert all(
        rules[1][i - 1] == rules[2][i - 1] == s.reference(i) for i in s.t.PRIMARY
    )
