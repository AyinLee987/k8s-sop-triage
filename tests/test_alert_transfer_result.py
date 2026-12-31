from scripts import alert_transfer_result as r


def test_commitment_loss_is_not_coverage():
    d = r.verified()
    v = d["total"]
    assert v["alerts"] == {"after": 20, "none": 70}
    assert v["any_errors"] == 20 and v["any_status"] == 90
    assert v["sent"] == 85 and v["prior_errors"] == ["q049"]
    assert v["common_cases"] == ["q019", "q041", "q058", "q082"]
    assert [len(v["common"][m]["hit"]) for m in r.METHODS] == [2, 2, 0]
    a = v["all"]["rpc"]
    assert a["offered"] == 20 and a["sent"] == 19
    assert len(a["hit"]) == 13 and len(a["losses"]) == 7
    assert not a["gains"] and not d["passed"]


def test_time_controls_and_early_veto():
    votes = {"votes": {"x": 3}, "unknown": 0, "tie": False, "pick": "x"}
    cases = {
        "k": {
            "trigger": {
                "n": 9,
                "missing": 0,
                "errors": 3,
                "first_errors": [-5, -4, -1],
                **dict.fromkeys(r.METHODS, votes),
            }
        }
    }
    prior = {"k": {"case": "k", "last": {"service": "y"}}}
    for d, good in [(0, False), (1, True)]:
        result = r.group(cases, {"k": {"target": "x", "delta": d}}, prior)
        assert bool(result["common_cases"]) == good
        assert bool(result["all"]["rpc"]["gains"]) == good


def test_breakdown():
    d = r.verified()
    assert len(d["groups"]) == 6
    for name, v in d["groups"].items():
        assert v["n"] == 15
        a = v["all"]["rpc"]
        assert len(a["losses"]) == {"mem": 5, "loss": 2}.get(name, 0)
        assert len(a["hit"]) == {"mem": 1, "loss": 12}.get(name, 0)
