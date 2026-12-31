from scripts import burst_order as t


def view(rows):
    finish = t.seconds(rows, 0)
    start = t.seconds(rows, 4)
    return t.choices(finish, start)


def test_same_second_is_a_set():
    a = (-33, "a", "up", "left", -33, "up")
    b = (-33, "b", "up", "right", -34, "up")
    c = (-1, "c", "up", "left", -36, "up")
    result = view([a, b, c])
    assert result["first"] is None and result["start"] == "left"
    assert result["last"] == "left" and result == view([c, b, a])


def test_partial_and_duplicate_observations():
    a = (-3, "a", None, "x", -5, "frontend")
    b = (-3, "b", None, None, -3, "frontend")
    c = (-1, "c", "y", "y", -1, "y")
    assert view([a, b, c])["first"] is None
    assert view([a, b, c])["alias"] == "frontend"
    assert view([a, b, c])["emitter"] is None
    assert view([a, a, c])["first"] == "x"
    assert view([a, a, c])["two"] is None
    assert view([a, (-3, "b", None, "x", -5, "frontend"), c])["two"] == "x"


def test_sealed_batches():
    out = t.verified()
    assert len(out) == 50
    for name, item in out.items():
        assert item["finish"][-1]["second"] == -1
        assert item["finish"][0]["second"] >= -60
        assert sum(g["spans"] for g in item["finish"]) == sum(
            g["spans"] for g in item["start"]
        )
