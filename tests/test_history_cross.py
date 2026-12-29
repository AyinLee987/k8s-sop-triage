import pytest

from scripts import history_cross as x
from scripts import history_cross_score as score


def test_distinct_copies_and_preservation():
    routes = x.routes()
    assert len(routes) == 42
    assert all(not any(routes[s].values()) for s in x.task.EXCLUDED)
    assert all(row["I"] == row["E"] for row in routes.values())
    assert routes["FL09-r2"] == {"O": [], "B": [2], "E": [], "I": []}
    assert routes["FL04-r2"] == {"O": [], "B": [], "E": [2], "I": [2]}
    jobs = x.plan(routes)
    assert len(jobs) == 102 and x.plan(routes) == jobs
    for r in (1, 2):
        ids = [(s, tuple(m)) for s, m, rep in jobs.values() if r == rep]
        assert len(ids) == len(set(ids)) == 51
        assert {s for s, m in ids if not m} == set(routes)


def test_only_exact_secondary_index():
    jobs = x.task.design()
    ledger = {k: {"alerts": [], "issue": ""} for k in jobs}
    eligible = {s: [2] for s in x.task.roster()}
    item = ledger["001"]
    item["alerts"] = [
        ["body", 0, [0, 8], "past"],
        ["list", 1, [0, 0, 10], "past"],
        ["list", 2, None, "past"],
    ]
    key = jobs["001"][0], 1
    assert not x.alerts(ledger, eligible)[key]
    item["alerts"] += [["list", 2, [1, 0, 9], "ignored"]] * 2
    assert x.alerts(ledger, eligible)[key] == {2}
    item["alerts"][-1][2][2] = 5
    with pytest.raises(ValueError):
        x.alerts(ledger, eligible)


def test_notes_and_no_edit():
    assert x.paper_text({"answer": "unreadable"}, []) == "unreadable"
    rows = [
        {"role": "primary", "object": "a", "cause": "primary"},
        {"role": "secondary", "object": "b", "cause": "other", "evidence": ["kept"]},
    ]
    obj = {"root_causes": rows, "not_causes": [], "unexplained": [], "explanation": "x"}
    paper = {"list": rows, "answer": "body\n\n```json\n" + x.h.encode(obj) + "\n```"}
    out = x.paper_text(paper, [2])
    assert out.startswith("body") and out.count("kept") == 1
    assert x.task.io.diagnosis_block(out)[0] == {**obj, "root_causes": rows[:1]}
    with pytest.raises(ValueError):
        x.paper_text(paper, [1])


def test_source_or_empty_list_keeps_the_original_and_records_why():
    rows = [{"role": "secondary", "object": "a"}]
    payload = x.h.encode({"root_causes": rows})
    papers = {
        "empty": {"answer": "body\n```json\n" + payload + "\n```", "list": rows},
        "bare": {"answer": payload, "list": rows},
        "unsupported": {"answer": "plain", "list": rows},
    }
    original = {k: {"O": [], "E": [1]} for k in papers}
    actions, skipped = x.preflight(papers, original)
    assert all(not arms["E"] for arms in actions.values())
    assert all(arms["E"] == [1] for arms in original.values())
    assert skipped == {
        ("empty", "E"): "empty",
        ("bare", "E"): "format",
        ("unsupported", "E"): "format",
    }


def test_metadata():
    history = score.legacy()
    assert len(history) == 42
    assert sum(r["success"] for s, r in history.items() if s.startswith(x.FORMAL)) == 16
    assert sum(r["success"] for r in history.values()) == 24
    moved = score.changes(x.routes(), list(history))
    assert moved["E"] == {
        "papers": 8,
        "items": 9,
        "targets": 8,
        "moved_targets": [["FL08-r3", 2]],
        "moved_other": 8,
    }
    assert moved["B"]["items"] == 4 and not moved["B"]["moved_targets"]


def trial():
    data = {}
    for k, (s, move, r) in x.plan(x.routes()).items():
        count = len(x.live.grade._truth(s[:4]))
        passed = not (s == "FL08-r3" and move)
        data[k] = {
            "issue": "",
            "usage": [60, 8, 5],
            "marks": {
                "causes": [["对", "对"]] * count,
                "success": passed,
                "strict": passed,
                "extra": int(not passed),
            },
        }
    return data


def test_pairs_do_not_drop_missing_or_count_as_gain():
    rows = trial()
    base = score.summarize(rows)
    assert base["pilot"]["stable"]["E"]["loss_either"] == ["FL08-r3"]
    assert not base["formal"]["stable"]["B"]["loss_either"]
    k = next(
        k
        for k, (s, m, r) in x.plan(x.routes()).items()
        if s == "FL08-r3" and m and r == 1
    )
    rows[k] = {"issue": "exit", "usage": None, "marks": None}
    outcome = score.summarize(rows)["pilot"]
    assert outcome["stable"]["E"]["missing_either"] == ["FL08-r3"]
    assert outcome["reads"][0]["arms"]["E"]["success"]["n"] == 17
    assert outcome["reads"][0]["arms"]["O"]["success"]["n"] == 18
    assert outcome["stable"]["I"]["loss_either"] == ["FL08-r3"]


def test_changed_actions_same_size(monkeypatch):
    rows = trial()
    routes = x.routes()
    routes["FL08-r1"]["I"] = []
    monkeypatch.setattr(x, "routes", lambda: routes)
    assert len(x.plan(routes)) == len(rows)
    with pytest.raises(ValueError):
        score.summarize(rows)


def test_cross_workflow_ledger():
    rows = x.h.get(x.ROOT / "HOLMES_REVISIONS.json")
    result = score.summarize(rows)
    assert result["cost"]["valid"] == 102
    for part, baseline, now, strict, old in [
        ("formal", 13, 13, 13, 14),
        ("pilot", 9, 13, 11, 11),
    ]:
        a, b = result[part]["reads"]
        assert a == b
        assert a["arms"]["E"] == a["arms"]["I"]
        assert a["arms"]["E"]["success"]["base"] == baseline
        assert a["arms"]["E"]["success"]["now"] == now
        assert a["arms"]["E"]["strict"]["now"] == strict
        assert a["arms"]["B"]["success"]["now"] == old
        assert not result[part]["stable"]["E"]["loss_either"]
    assert result["formal"]["reads"][0]["legacy"]["success"]["loss"] == [
        "FL02-r2",
        "FL03-r3",
        "FL10-r1",
    ]
    assert result["pilot"]["stable"]["E"]["sites"] == ["FV01", "FV08"]


def test_reject_missing_job_or_tampered_result():
    rows = trial()
    rows["001"]["marks"]["strict"] = not rows["001"]["marks"]["strict"]
    with pytest.raises(ValueError):
        score.summarize(rows)
    del rows["001"]
    with pytest.raises(ValueError):
        score.summarize(rows)
