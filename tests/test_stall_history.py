from scripts import stall_history as t

MS = t.MS


def test_real_history():
    pair = t.verified()
    assert pair["smoke"]["quality"]
    r = pair["formal"]
    assert r["quality"] and not r["keep"]
    assert r["costs"]["100"] == {"planned": 428, "actual": 355, "skipped": 73}
    assert r["costs"]["1000"]["actual"] == 43
    for grace, score in r["totals"].items():
        assert score["100"]["B"]["absent"] == 16
        assert score["1000"]["B"]["slow"] == 2
        assert score["after"]["B"]["absent" if grace == "0" else "fast"] == 16
        assert score["wire"]["B"]["slow"] == score["sync"]["B"]["slow"] == 16


def test_waiting_for_reply_does_not_leak_its_finish():
    same = [(0, 102 * MS)]
    assert t.classify(same, 90 * MS, 0)["label"] == "pending"
    v = t.classify(same, 100 * MS, 0)
    assert v == t.classify([(0, 1000 * MS)], 100 * MS, 0)
    assert v["lower"] and v["label"] == "bound"
    assert t.classify(same, 100 * MS, 50)["label"] == "slow"
    assert t.classify([(0, 100 * MS - 1)], 100 * MS, 0)["label"] == "fast"


def test_after_return_is_not_excluded():
    call = {"sent": MS, "end": 115 * MS, "after": [116 * MS, 222 * MS]}
    slots = [
        [0, 0, 100 * MS],
        [MS, MS, 101 * MS],
        [102 * MS, None, None],
        [115 * MS, 115 * MS, 330 * MS],
    ]
    d = t.samples_for(
        call,
        {"100": slots, "1000": []},
        {"round_ms": 105, "skew_ms": 0.01, "ping_ms": 104},
    )
    assert d["100"] == [(MS, 101 * MS)]
    assert t.classify(d["1000"], 115 * MS, 500)["label"] == "absent"
    assert t.classify(d["after"], 115 * MS, 0)["label"] == "absent"
    assert t.classify(d["after"], 115 * MS, 50)["label"] == "pending"
    assert t.classify(d["after"], 115 * MS, 500)["seen_ns"] == 107 * MS
    assert t.classify(d["wire"], 115 * MS, 500)["seen_ns"] == -9 * MS


def test_multiple_measurements_count_once():
    s = t.classify(
        [(0, 200 * MS), (201 * MS, 330 * MS), (332 * MS, 900 * MS)], 450 * MS, 0
    )
    assert s == {
        "label": "slow",
        "sent": 3,
        "pending": 1,
        "lower": True,
        "seen_ns": -250 * MS,
    }
