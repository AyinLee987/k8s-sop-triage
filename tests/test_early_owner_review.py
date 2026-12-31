from scripts import early_owner_review as r


def test_locked_prior_with_each_arm():
    first = r.verified()
    assert first["seal"]["shape"] == r.h.digest(r.t.REVIEW)
    assert not any(x["issue"] for x in first["first"].values())
    for scene in r.t.CASES:
        slots = [(a, i) for s, a, i in first["jobs"].values() if s == scene]
        assert sorted(slots) == [("A", 1), ("A", 2), ("B", 1), ("B", 2)]
