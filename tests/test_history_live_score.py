import pytest

from scripts import history_live_score as s

t = s.t


def item(x):
    return {"issue": "", "usage": [25, 4, 1], "marks": x}


def example():
    states = {k: {"state": "complete", "eligible": []} for k in t.identities()}
    states["001"]["eligible"] = [2]
    states["002"]["state"] = "timeout"
    states["003"]["state"] = "unstructured"
    review = {
        k: item([["list", 2, [0, 2, 12]]] if slot == "001" else [])
        for k, (slot, _, _) in s.schedule(states).items()
    }
    cues = s.alert_ids(states, review)
    eligible = {k: v["eligible"] for k, v in states.items()}
    jobs = t.next_jobs(eligible, cues)
    edits = {k: item([2] if a != "A" else []) for k, (_, a, _) in jobs.items()}
    routes = t.decisions(eligible, cues, {k: v["marks"] for k, v in edits.items()})
    grades = {}
    for k, (slot, m, _) in t.grade_jobs(
        {k: v for k, v in routes.items() if k != "002"}
    ).items():
        ok = slot != "001" or bool(m)
        grades[k] = item(
            {
                "success": ok,
                "strict": ok,
                "causes": [["对", "对"]],
                "extra": int(not ok),
            }
        )
    return {"papers": states, "review": review, "editor": edits, "grade": grades}


def test_grades_remain_separate():
    data = example()
    r = s.summarize(data)
    assert r["edits"] == 1 and r["timeout"] == ["002"]
    for read in r["reads"]:
        g = read["vs_original"]
        assert g["O"]["now"] == 2 and g["O"]["n"] == 4
        assert g["A"]["gain"] == []
        assert g["E"]["gain"] == g["D"]["gain"] == ["001"]
        assert g["E"]["now"] == 3
    key = next(iter(data["grade"]))
    data["grade"][key] = {"marks": None, "issue": "exit", "usage": None}
    r = s.summarize(data)
    assert r["cost"]["grade"]["unknown"] == 1
    assert min(x["n"] for x in r["reads"][0]["vs_original"].values()) == 3
    assert min(x["n"] for x in r["reads"][1]["vs_original"].values()) == 4


@pytest.mark.parametrize(
    "part,index,coord",
    [
        ("body", 1, [1, 9]),
        ("body", 0, [1, 2]),
        ("list", 0, [9, 10, 21]),
        ("list", 2, [3, 10]),
        ("list", 2, [0, 1, 222]),
        ("list", True, None),
    ],
)
def test_alert_binding(part, index, coord):
    data = example()
    data["review"]["001"]["marks"] = [[part, index, coord]]
    with pytest.raises(ValueError):
        s.summarize(data)


def test_missing_sessions():
    for group in ("review", "editor", "grade", "papers"):
        data = example()
        data[group].pop("001")
        with pytest.raises(ValueError):
            s.summarize(data)
