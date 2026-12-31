from scripts import dispatch_result as d


def test_citation_boundary_and_unavailable_vote():
    item = {
        "score": 67,
        "span": [1, 5],
        "other": "blue",
        "bad_quote": False,
        "bad_other": False,
    }
    invalid = {**item, "score": None, "span": None, "other": None, "bad_quote": True}
    pairs = [
        [item, {**item, "span": [5, 7]}],
        [item, {**item, "span": [4, 9]}],
        [item, invalid],
        [item, None],
    ]
    assert d.readings(pairs) == {
        "n": 4,
        "score_twice": 2,
        "quoted_twice": 2,
        "overlap": 1,
        "alternate_twice": 2,
        "missing_slots": 1,
        "bad_quote": 1,
        "bad_other": 0,
    }


def fixture():
    rows, truth, items = {}, {}, {}
    # The first wrong service is held on later evidence. Another case is misrouted twice.
    for k in ("x", "q014", "q072", "z"):
        rows[k] = {}
        truth[k] = {"service": "yes"}
        for r in d.a.ORIGINS:
            bad = k == "x" and r == "first" or k == "q014" and r in ("A1", "B2")
            rows[k][r] = {
                "service": "no" if bad else "yes",
                "dispatch": "hold" if k == "z" or k == "x" and r != "first" else "send",
                "word": True,
            }
            scores = {"A": 95 if k == "q072" else 10, "B": 99 if bad or k == "z" else 1}
            items[k, r] = {
                arm: [
                    {
                        "score": v,
                        "span": [1, 5],
                        "other": None,
                        "bad_quote": False,
                        "bad_other": False,
                    }
                    for _ in (1, 2)
                ]
                for arm, v in scores.items()
            }
    return rows, truth, items


def test_actual_visits_and_unique_tickets_are_distinct():
    rows, truth, items = fixture()
    votes = d.ratings(items)
    score = d.policy.score(rows, truth, votes=votes)
    stages = d.describe(score, rows, items)
    assert stages["first"]["sent"] == 3
    assert stages["later"]["sent"] == 8
    assert stages["combined"]["wrong"] == 3
    all_methods = stages["combined"]["methods"]
    assert all_methods["A"]["caught"] == 0
    assert all_methods["A"]["delayed"] == 5
    assert all_methods["B"]["caught"] == 3
    assert all_methods["B"]["wrong_tickets"] == 2
    assert all_methods["B"]["passed_correct"] == 6
    assert all_methods["B"]["evidence"]["selected"]["n"] == 5
    assert all_methods["B"]["evidence"]["caught"]["quoted_twice"] == 3
    assert all_methods["none"]["missed"] == 3
    assert all_methods["none"]["passed"] == 11
    cases = d.cases(score, rows, truth, votes)
    assert set(cases) == {"x", "q014", "q072"}
    assert cases["q014"]["stages"]["A1"]["wrong_send"]
    assert cases["q014"]["stages"]["A1"]["position"]["B"] == 1
    assert cases["x"]["stages"]["B2"]["position"]["B"] is None


def test_keep_missing_slots():
    rows, truth, items = fixture()
    items["x", "first"]["B"][1] = None
    votes = d.ratings(items)
    assert votes["x", "first"]["B"] == [99, None]
    score = d.policy.score(rows, truth, votes=votes)
    summary = d.describe(score, rows, items)
    assert summary["first"]["methods"]["B"]["missed"] == 1
