from scripts import replica_gap_score as s


def test_blinded_and_truth_linkage():
    v = s.verified()
    p = v["summary"]
    assert p["seen"]["services"] == 96
    assert p["projections"] == {"returned": 51, "omitted": 41, "separate": 4}
    assert p["missing"]["services"] == 24
    assert p["pending"]["services"] == 26
    assert p["same_query"]["missing"] == p["missing"]
    assert len(p["same_query"]["ids"]) == 16
    assert p["same_query"]["prior"] == 15
    assert p["same_query"]["pending_queries"] == 10
    assert p["same_query"]["pending_rows"] == 74
    assert p["returned_without_value"] == p["partial"] == 0


def test_more_checks_without_more_missed_items():
    v = s.verified()
    m = v["methods"]
    assert v["baseline"] == {"hit": 13, "missed_item": 1, "none": 28}
    assert m["drop"]["ties"] == ["FL04-r1", "FV07-r1"]
    assert m["wide_drop"]["outcomes"] == {"missed_item": 1, "no_cpu": 2}
    assert m["alone"] == m["metric"] == m["wide_metric"] == m["wide_alone"]
    assert m["metric"]["outcomes"] == {"hit": 2, "missed_item": 1}
    for row in m.values():
        assert row["requests"] == row["inline"]
        assert row["new_missed"] == ["FL08-r2"]
        assert row["naturally_completed"] == row["overlap"] == 0


def test_timely_and_unique():
    m = s.verified()["methods"]["metric"]["rows"]["FL08-r2"]
    assert (m["at"], m["remaining"], m["ids"]) == (7, 19, [11])
    assert m["service"] == "cartservice"
    x = s.gap.verified()
    slot = x["cases"]["FL08-r2"]["choices"]["metric"]["candidates"]["cartservice"]
    assert slot["metric"][0] == [4, 2, 3]
    assert slot["metric"][3:] == [9, 75, 30]
    assert slot["limits"] == [300, 30]
    assert not x["cases"]["FV08-r3"]["history"]


def test_rollup_does_not_treat_supplement_as_a_win():
    plan = {
        "a": {
            "choices": {
                "m": {
                    "at": 4,
                    "selected": "cartservice",
                    "candidates": {"cartservice": {"old_seen": False, "order": "rev"}},
                }
            },
            "history": {
                "cartservice": {
                    "first": {"add_column": None, "calls": [1, 3]},
                    "complete": 6,
                }
            },
        }
    }
    prior = {"a": {"choices": {"paired": {"selected": "cartservice"}}}}
    truth = {"a": {"service": "cartservice", "issue": "location"}}
    y = s.evaluate(plan, truth, prior, {"a": {"turns": 6}}, "m")
    assert y["missed"] == ["a"] and not y["new_missed"]
    assert y["naturally_completed"] == 1 and y["rows"]["a"]["later"] == 2
    assert y["inline"] == 0
