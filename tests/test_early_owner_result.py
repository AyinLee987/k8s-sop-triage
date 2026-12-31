from scripts import early_owner_result as p


def item(mechanism="network", action="dispatch", service="checkoutservice"):
    return {"service": service, "action": action, "mechanism": mechanism, "page": 112}


def test_retraction_is_strict_and_watch_is_separate():
    truth = {"checkoutservice": "app"}
    after = {"entries": [item("app")], "retract": []}
    r = p.compare([item()], after, truth)
    assert r["changed_only"] == ["checkoutservice"] and r["failed_to_mark"] == [1]
    after["retract"] = [1]
    r = p.compare([item()], after, truth)
    assert r["retracted"] == ["checkoutservice"] and not r["filled"]
    r = p.compare([item(action="watch")], after, truth)
    assert (
        r["false_mark"] == [1]
        and r["filled"] == ["checkoutservice"]
        and not r["retracted"]
    )


def test_correct_mechanism_can_still_lose_cpu():
    truth = {"checkoutservice": "app", "adservice": "cpu"}
    a = [item(), item("cpu", service="adservice")]
    r = p.compare(a, {"entries": [item("app")], "retract": [1, 2]}, truth)
    assert r["cpu_lost"] == ["adservice"] and not r["exact"] and r["retracted"]
    r = p.compare(
        a, {"entries": [item("app"), item(service="frontend")], "retract": [1]}, truth
    )
    assert r["wrong_target"] == r["new_wrong"] == ["frontend"] and r[
        "failed_to_mark"
    ] == [2]


def test_simple_does_not_change_unrelated_or_unconfirmed_entries():
    a = [item(), item(action="watch", service="adservice")]
    for route in (
        ["another", "app"],
        None,
        ["adservice", "app"],
        ["checkoutservice", "network"],
    ):
        assert p.simple(a, route, "switch") == {"entries": a, "retract": []}
    r = ["checkoutservice", "app"]
    assert p.simple(a, r, "hold")["entries"][0]["action"] == "watch"
    assert p.simple(a, r, "switch")["entries"][0]["mechanism"] == "app"
    assert a[0]["mechanism"] == "network" and a[0]["action"] == "dispatch"


def test_strict_paired_cases_and_lost_existing_dispatch():
    data = p.verified()
    c = data["counts"]
    assert c["same"]["misrouted"] == 2
    assert c["B"]["retracted"] == c["B"]["withdrawn"] == 1
    assert c["B"]["filled"] == 5 and c["B"]["lost"] == 1
    assert c["A"]["n"] == data["complete_pairs"] == 9
    assert c["switch"]["retracted"] == 2 and c["same"]["exact"] == 1
    assert not data["advance"]
    for row in data["cases"]:
        b = row["states"]["B"]
        if row["scene"] == "FV07" and row["rep"] == 2:
            assert b["failed_to_mark"] == [1] and b["lost"] == ["emailservice"]
        if row["scene"] == "H02" and row["rep"] == 2:
            assert b["retracted"] == ["recommendationservice"] and not b["exact"]
        if row["scene"] == "H04" and row["rep"] == 1:
            assert row["states"]["A"] is None
