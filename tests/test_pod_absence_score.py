import json

from scripts.pod_absence_score import WINDOWS, score


def log(n, rule="", pod="p", container="c"):
    return {
        "n": n,
        "pod": pod,
        "container": container,
        "service": "cartservice",
        "alerts": {w: rule.split() for w in WINDOWS},
    }


def case(*logs, calls=32):
    return {"calls": calls, "logs": list(logs)}


def test_first_repeat_and_success_after_switch_are_local_and_ordered():
    a, b = "287-FL01", "313-FV07"
    cases = {
        a: case(
            log(3, "A"),
            log(7, "R"),
            log(11, container="b"),
            log(14, "A", pod="q"),
            calls=18,
        ),
        b: case(log(1, container="b"), log(4, "A"), log(6, "K"), calls=6),
    }
    data = score(
        cases,
        {a: ["missing", "missing", "ok", "missing"], b: ["ok", "missing", "other"]},
    )
    json.dumps(data)
    assert data["totals"]["first"] == 3
    assert data["totals"]["repeat"] == 1
    assert data["after"]["changed_ok"] == [[a, 11]]
    assert data["after"]["remaining"] == 29 + 28
    assert data["after"]["later"] == 15 + 2
    assert data["missing"][0]["remaining"] == 29 and data["missing"][0]["later"] == 15
    assert data["missing"][1]["changed_ok"] == [11]
    row = data["windows"]["2"]["A"]
    assert row["first_alert"] == {a: 3, b: 4}
    assert row["precision"] == row["first_recall"] == 1
    assert row["recall"] == 0.75 and row["missed"] == [[a, 7]]
    assert data["windows"]["2"]["K"]["other"] == 1
    assert data["windows"]["2"]["none"]["precision"] is None
    assert data["stop_at_A"] and data["advance"]
    assert not data["checks"]["R"]["consider"]


def test_all_h_scenes_and_original_fl08_count_as_one_family():
    keys = ["313-FL08", "316-H01", "316-H02", "318-H03", "318-H04"]
    data = score({s: case(log(1, "A")) for s in keys}, {s: ["missing"] for s in keys})
    scope = data["windows"]["2"]["A"]["fresh"]
    assert scope["n_scenes"] == 5 and scope["families"] == ["FL08"]
    assert not scope["cross"] and not data["advance"]


def test_first_hits_not_replaced_by_repeat_hits():
    keys = ["287-FL01", "313-FL06"]
    data = score(
        {k: case(log(2), log(3, "A R")) for k in keys},
        {k: ["missing", "missing"] for k in keys},
    )
    row = data["windows"]["0"]["R"]
    assert row["scope"]["cross"] and not row["fresh"]["cross"]
    assert row["first_hit"] == dict.fromkeys(keys, 3)
    assert not data["stop_at_A"] and not data["advance"]


def test_any_window_disturbance_blocks_simple_rule_and_strict_improvement_required():
    keys = ["287-FL04", "313-FV08"]
    cases = {k: case(log(1, "A K AK D"), log(2, "A")) for k in keys}
    outcomes = {k: ["missing", "ok"] for k in keys}
    data = score(cases, outcomes)
    assert not data["checks"]["A"]["safe"]
    assert data["checks"]["AK"]["against"]["A"]
    assert data["checks"]["AK"]["consider"]
    assert not data["checks"]["D"]["against"]["AK"]
    for c in cases.values():
        c["logs"][1]["alerts"]["5"] = []
    data = score(cases, outcomes)
    assert not data["checks"]["A"]["safe"]
    assert not data["checks"]["AK"]["consider"] and not data["advance"]


def test_compare_first_identity_not_just_count():
    keys = ["287-FL04", "313-FV08"]
    data = score(
        {k: case(log(1, "A"), log(3, "K", pod="q"), log(4, "A")) for k in keys},
        {k: ["missing", "missing", "ok"] for k in keys},
    )
    assert data["checks"]["K"]["cross"]
    assert not data["checks"]["K"]["against"]["A"]
    assert not data["advance"]


def test_no_missing_never_advances_and_broken_records_are_reported():
    data = score(
        {
            "a": case(log(1)),
            "b": case(log(1)),
            "c": case(log(2), log(1)),
            "d": case(log(1)),
        },
        {"a": ["ok"], "b": [], "c": ["ok", "missing"], "e": []},
    )
    assert data["excluded"] == {
        "b": "outcomes",
        "c": "order",
        "d": "absent",
        "e": "absent",
    }
    assert data["totals"]["scenes"] == 1
    assert data["windows"]["5"]["A"]["recall"] is None
    assert not data["stop_at_A"] and not data["advance"]
