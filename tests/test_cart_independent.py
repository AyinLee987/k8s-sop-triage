from scripts import cart_independent as t


def test_scope_of_new_evidence():
    d = t.verified()
    items = d["items"]
    first = t.stage(items, d["first"])
    assert len(first.jobs) == 24
    for j, text in first.prompts.items():
        k, _, _ = first.jobs[j]
        assert (
            "SERVING" not in text
            and "此前登记" not in text
            and "Health/Check" not in text
        )
        assert "seq" not in text and "arm" not in text
        assert text == t.TASK + "\n" + t.h.encode(items[k]["core"])
    before = {
        (k, r): {"cart": "open", "follow": "yes", "evidence": "not_to_include"}
        for k, r, _ in first.jobs.values()
    }
    later = t.stage(items, d["later"], before)
    assert len(later.jobs) == 48
    for j, text in later.prompts.items():
        k, _, b = later.jobs[j]
        assert d["groups"][k] in ("D", "b")
        assert "not_to_include" not in text
        assert ("SERVING" in text) == (b != "again")
        assert ("购物车健康往返毫秒" in text) == (b == "timing")
