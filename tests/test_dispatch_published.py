from scripts import dispatch_result as d


def test_rebuild_published_report_from_scores():
    x = d.verified()
    assert not x["score"]["advance"]
    assert sum(v["calls"] for v in x["usage"].values()) == 200
    summary = x["summary"]
    assert (summary["combined"]["sent"], summary["combined"]["wrong"]) == (386, 11)
    for arm, n in (("A", 4), ("B", 3)):
        first = summary["first"]["methods"][arm]
        late = summary["later"]["methods"][arm]
        assert first["reviewed"] == 4 and first["caught"] == n
        assert late["reviewed"] == late["delayed"] == 36
        assert late["missed"] == 6 and late["caught"] == 0
        assert summary["combined"]["methods"][arm]["evidence"]["wrong"]["overlap"] == 11
        cond = x["conditioned"][arm]
        assert cond["first"]["expected_visits"] == n
        assert cond["later"]["expected_visits"] == 0


def test_published_queues_omit_an_entire_service():
    x = d.verified()
    for arm in ("A", "B"):
        source = x["conditioned"][arm]["sources"]
        subjects = [source[r]["strata"]["checkoutservice"] for r in d.a.ORIGINS[1:]]
        assert sum(s["n"] for s in subjects) == 77
        assert sum(s["selected"] for s in subjects) == 0
        assert sum(s["wrong"] for s in subjects) == 6
    for k, count in (("q014", 2), ("q049", 4), ("q072", 0)):
        later = x["examples"][k]["stages"]
        assert sum(later[r]["wrong_send"] for r in d.a.ORIGINS[1:]) == count
