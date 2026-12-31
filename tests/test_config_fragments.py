from scripts import config_fragments as m


def test_two_segments_do_not_count_as_a_pair():
    x = m.occurrences(["A=B", "C"], ("test", "server", "A", "C"))
    z = m.summary({"cut": 8, "events": [[3, 8, True, x, [], x]]}, True)
    assert z["A"]["key"] == z["A"]["value"] == [3]
    assert z["A"]["both"] == []


def test_difference_is_not_a_verified_binding():
    all_cases = m.verified()
    seen = all_cases["early"]
    assert len(seen) == 6
    assert [k for k, r in seen.items() if r["A"]["both"]] == [
        "FL05-r1",
        "FL09-r1",
        "FL09-r3",
    ]
    assert all(not r["D"]["both"] and not r["A"]["with_name"] for r in seen.values())
    assert all(r["A"]["both"] == r["F"]["both"] for r in seen.values())
    assert seen["FL05-r1"]["A"]["service"] == [13]
    assert all(r["D"]["value"] for r in seen.values() if r["A"]["both"])
    assert all_cases["full"]["FL05-r2"]["D"]["both"] == [22]
