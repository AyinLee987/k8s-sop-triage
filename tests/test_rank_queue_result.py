from scripts import rank_queue_result as r


def test_replay_matches_archive_and_accounting():
    obj = r.verified()
    data = obj["result"]
    assert data["n"] == 90 and data["budget"] == 30
    for key in ("plain", "first"):
        methods = data[key]["methods"]
        base = methods["priority"]
        for v in methods.values():
            assert v["hold"] + v["send_right"] + v["send_wrong"] == 90
            assert v["hits"] - base["hits"] == len(v["gain"]) - len(v["loss"])
            assert len(v["entered"]) == len(v["displaced"])
            assert set(v["old_wrong"]) == set(data["old_wrong"])


def test_original_case_order_and_pairing():
    times = r.verified()["time"]
    for key in ("before_after", "before_original", "disjoint"):
        row = times[key]
        assert set(row["same"]) <= set(row["valid"])
        assert len(row["same"]) == sum(row["leaders"].values())
