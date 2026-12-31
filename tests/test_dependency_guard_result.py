from scripts import dependency_guard_result as r


def test_check_proposals_per_handoff_and_deduplicate():
    result = r.verified()
    events = r.t.verified()
    assert len(events) == 50 and len(result["rows"]) == 80
    for group in ("u", "q"):
        for dispatch in ("hold", "send"):
            rows = {
                j: v
                for j, v in result["rows"].items()
                if j.startswith(group) and v["dispatch"] == dispatch
            }
            info = result["groups"][group][dispatch]
            assert len(rows) == info["n"]
            assert info["cases"] == len({v["case"] for v in rows.values()})
            for name, record in info["policies"].items():
                assert record["hit"] == sum(
                    row["old_hit"] if name in row["veto"] else row["interface_hit"]
                    for row in rows.values()
                )
                assert set(record["blocked_cases"]) == {
                    v["case"]
                    for v in rows.values()
                    if v["old_hit"] and name in v["veto"]
                }
                assert set(record["lost_cases"]) == {
                    v["case"]
                    for v in rows.values()
                    if v["interface_hit"] and name in v["veto"]
                }


def test_linked_evidence_requires_a_voting_trace():
    for event in r.t.verified().values():
        alarm = event["alarm"]
        for edge, n in alarm["linked"].items():
            assert 0 <= alarm["earlier"].get(edge, 0) <= n <= alarm["voter_ids"]
            assert n <= alarm["pairs"][edge]
            assert edge.split(">")[0] == event["pick"]
        assert not event["history"]["linked"]


def test_interactive_report_is_current():
    html = r.render()
    assert r.t.DOC.with_suffix(".html").read_text(encoding="utf8") == html
    assert "__DATA__" not in html and '"traceID":' not in html
