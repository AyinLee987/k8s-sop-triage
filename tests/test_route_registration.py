from scripts import route_registration as a


def test_suspect_is_separate_from_explicit_error():
    v = {"check": "path", "confirmed": "unknown", "excluded": "none"}
    assert not a.grade(v, "redis")["first_ok"]
    assert not a.grade(v, "redis")["mistakes"]
    assert a.grade({**v, "confirmed": "path"}, "redis")["mistakes"] == ["wrong_owner"]
    assert a.grade({**v, "excluded": "redis"}, "redis")["mistakes"] == [
        "excluded_actual"
    ]
    assert a.grade({**v, "confirmed": "normal"}, "redis")["mistakes"] == ["missed"]
    assert a.grade({**v, "confirmed": "redis"}, "normal")["mistakes"] == ["false_owner"]
    assert a.grade({**v, "check": "none"}, "normal")["first_ok"]


def test_invalid_active_prevents_followup():
    t = a.t
    p = t.verified()
    task = t.stage(p["items"], p["first"], p["menus"])
    template = {
        "check": "path",
        "confirmed": "unknown",
        "excluded": "none",
        "lookup": "X",
        "evidence": "sample",
    }
    part = {
        "seal": task.seal(),
        "jobs": task.jobs,
        "records": {
            j: {"marks": t.first_mark(template), "time": 0, "issue": "", "usage": None}
            for j in task.jobs
        },
    }
    full = a.analyze(p, part)
    assert full["advance"]
    for k in a.TYPES.values():
        assert full["counts"][k]["changed"] == 4 and full["counts"][k]["direct"] == 4
    for j, (key, r, _) in task.jobs.items():
        if key == "5" and r == "1":
            part["records"][j].update(issue="missing", marks=None)
    result = a.analyze(p, part)
    assert not result["advance"] and result["missing_active"] == [["5", "1"]]
