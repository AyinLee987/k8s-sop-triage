from scripts import startup_window_check as t


def test_stable_boundaries_and_prior_activity():
    rows = [
        (-301, "demo", "server started"),
        (-300, "demo", "abc"),
        (-150, "Demo", '{"msg":"Idle"}'),
        (-1, "demo", "  "),
        (0, "demo", '{"message":"listening on: 8080"}'),
        (149, "demo", "Profiler disabled."),
        (150, "demo", "No issue"),
        (300, "demo", "server started"),
    ]
    counts = t.recount(rows, ["demo"], 0)
    assert counts == {"demo": [[1, 0, 0], [1, 0, 0], [2, 1, 1], [1, 0, 0]]}
    assert t.pick(counts) == "demo"
    counts["demo"][1][1] = 1
    assert t.pick(counts) is None


def test_verified_count_crosscheck():
    report = t.verified()
    assert len(report["proof"]) == 30
    assert report["counts"] == {"absent": 3, "correct": 27}
