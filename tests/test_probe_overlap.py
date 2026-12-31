from scripts import probe_overlap as v

MS = v.MS


def test_tail_clips_actual_intersection():
    seq = [
        (1, 1, 200 * MS),
        (2, 50 * MS, 150 * MS),
        (3, 100 * MS, 201 * MS),
        (4, 100 * MS + 1, 211 * MS),
    ]
    assert v.tail(seq, 200 * MS, 0) == [1, 2]
    assert v.tail(seq, 200 * MS, 50) == [1, 2, 3]
    assert v.tail(seq, 200 * MS, 500) == [1, 2, 3]


def test_artificial_gate_does_not_count_as_real_evidence():
    call = {"call": MS, "sent": 302 * MS, "end": 351 * MS}
    probes = [[10 * MS, 11 * MS, 349 * MS]]
    d = v.check(probes, call, {"control_ms": 300}, 500)
    assert d["tail"] == d["early"] == [1]
    assert d["shift"] is None
    assert d["early_verified"] == d["lower"] == d["forward"] == d["launched"] == []


def test_shared_slow_probe_is_counted_once_per_window():
    c = {"call": 0, "sent": 300 * MS, "end": 600 * MS}
    d = v.check([[10, 20, 550 * MS]], c, {"control_ms": 300}, 0)
    rows = [{**d, "window": w} for w in (1, 1, 2)]
    q = v.tally(rows)
    assert q["distinct_pings"] == 2 and q["max_bills"] == 2


def test_public_outputs():
    d = v.verified()
    assert d["keep"]
    for k, correct, extra, shift in (("100", 16, 16, 9), ("1000", 6, 4, 1)):
        for grace in ("0", "50", "500"):
            g = d["results"][k][grace]["summary"]
            b = g["B"]
            assert (
                b["distinct_pings"] == b["tail_verified"] == b["paired_tail"] == correct
            )
            assert b["checked_gain"] == extra
            assert b["shift"] == shift and b["eligible_shift"] == 16
            assert not g["H"]["tail"] and not g["A"]["tail"]
