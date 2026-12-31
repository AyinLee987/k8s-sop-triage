from scripts import pod_absence_result as r


def test_public_panel_and_coverage():
    cases = r.trial.verified()
    results = r.verified()
    need = results["totals"]
    assert not results["excluded"]
    assert [
        need[k]
        for k in (
            "scenes",
            "calls",
            "logs",
            "missing",
            "first",
            "repeat",
            "ok",
            "other",
        )
    ] == [19, 484, 351, 34, 30, 4, 317, 0]
    assert need["scope"]["n_scenes"] == 10 and need["scope"]["n_families"] == 8
    assert results["stop_at_A"]
    windows = results["windows"]
    assert all(row == windows["2"] for row in windows.values())
    assert [k for k, v in results["checks"].items() if v["consider"]] == ["A"]
    for gap in windows:
        coverage = sum(
            "table" in e["prior"][str(e["cut"][gap])]
            for item in cases.values()
            for e in item["logs"]
        )
        assert coverage == {"0": 350, "1": 350, "2": 350, "5": 334}[gap]


def test_two_distinct_event_based_failures_and_late_budget():
    results = r.verified()
    w = results["windows"]["2"]
    assert w["K"]["requests"]["ok"] == [["316-H01", 13]]
    assert w["D"]["missed_first"] == [["313-FL06", 24]]
    assert w["A"] == w["AK"]
    assert w["R"]["hits"] == w["R"]["repeat"] == 4
    after = results["after"]
    assert not after["changed_ok"] and not after["same_ok"]
    assert after["remaining"] == 76 and after["later"] == 30
    assert min(after["first"].values()) == 22 and max(after["first"].values()) == 26


def test_the_outcome_is_never_derived_from_an_alert():
    log = {"command": ["logs", "pod"], "sha": "abc", "error": False}
    assert r.outcomes([({"digest": "x"}, log, {"sha": "abc"})]) == ["ok"]
    assert r.outcomes([({}, {"command": ["logs", "pod"], "error": True}, None)]) == [
        "other"
    ]
