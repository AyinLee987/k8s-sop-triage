from scripts import cart_independent_first as a


def fake(n):
    t = a.t
    p = t.verified()
    stage = t.stage(p["items"], p["first"])
    keys = [k for k, g in p["groups"].items() if g == "D"]
    part = {"seal": stage.seal(), "jobs": stage.jobs, "records": {}}
    for j, (k, rep, _) in stage.jobs.items():
        claim = "excluded" if k in keys[:n] or (k in keys and rep == "2") else "open"
        ans = stage.decode(j, {"cart": claim, "follow": "no", "evidence": "sample"})
        part["records"][j] = {"usage": None, "marks": ans, "issue": "", "time": 1}
    return p, part


def test_repeated_wrong_exclusion_needed():
    p, q = fake(1)
    one = a.analyze(p, q)
    assert one["counts"]["D"]["false_exclusion"] == 5
    assert one["counts"]["D"]["open_but_drop"] == 3
    assert one["counts"]["D"]["twice_excluded"] == 1
    assert not one["advance"]
    p, q = fake(2)
    assert a.analyze(p, q)["advance"]
    j = next(j for j, (k, r, _) in q["jobs"].items() if p["groups"][k] == "b")
    q["records"][j].update(issue="missing", marks=None)
    assert not a.analyze(p, q)["advance"]


def test_no_denial_at_cost_of_keeping_all():
    d = a.verified()["result"]
    assert d["cost"]["valid"] == 24 and not d["advance"] and not d["repeated"]
    assert all(
        s["continue"] == s["valid"] == s["keep_all"] for s in d["counts"].values()
    )
    for arm in ("D", "b"):
        assert (
            d["counts"][arm]["open"] == 8 and d["counts"][arm].get("excluded", 0) == 0
        )
    assert d["counts"]["D"]["warn"] == 8 and d["counts"]["b"]["warn"] == 0
