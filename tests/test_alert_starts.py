from scripts import alert_starts_result as r


def test_upper_and_lower_edge():
    rows = [(t, "a", "Server started") for t in (169, 170, 499, 500, 529, 530)]
    assert r.t.offsets(rows, ["a"], 500) == {"a": [-330, -1, 0, 29]}


def test_unrelated_start_and_early():
    cases = {"a": {"trigger": {"rpc": {"pick": "x"}}}}
    source = {"a": {"windows": {"now": {"pick": "z"}}}}
    for delta, reason in [(0, "early"), (1, "conflict")]:
        truth = {"a": {"target": "x", "delta": delta}}
        x = r.evaluate(source, cases, truth, {}, "now")
        assert x["reasons"] == {reason: 1}
        assert x["joint"]["offered"] == 0


def test_cross_group_effects():
    saved = r.verified()
    now = saved["all"]["now"]
    assert now["reasons"] == {"agree": 2, "none": 18, "no_alert": 70}
    assert len(now["lost"]) == 11 and len(now["avoided"]) == 7
    wait = saved["all"]["wait"]
    assert len(wait["later_mark"]) == 10
    assert wait["joint"]["losses"] == ["q026", "q058", "q082"]
    assert saved["without_q058"]["wait"]["joint"]["losses"] == ["q026", "q082"]
    assert len(saved["code"]["wait"]["lost"]) == 3
