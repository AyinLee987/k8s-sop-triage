"""Counter removal is not evidence of a corrected network diagnosis."""

from scripts import nic_ablation_score as s


def test_source_header_and_repetition():
    shown = {
        1: "data before: abcdefghi abcdefghi",
        2: "unverified",
        3: "header......abcdefgh",
    }
    offset = {1: 12, 2: None, 3: 12}
    assert s.cite(shown, offset, 1, "abcdefghi") == "multiple"
    assert s.cite(shown, offset, 1, "data before") == "header"
    assert s.cite(shown, offset, 2, "unverified") == "unverified"
    assert s.cite(shown, offset, 3, "abcdefgh") == "unique"
    assert s.cite(shown, offset, 1, "missing book") == "absent"


def test_verify_historical_response_envelopes():
    groups = {}
    for case, x, _ in s.m.redecision.histories():
        if case in s.q.CASES:
            ticket, pages, _ = s.q.selection(x)
            bounds = s.ranges(x, pages, case)
            groups[case] = bounds
            for arm in s.q.ARMS:
                _, shown = s.q.display(ticket, pages, arm)
                for n, start in bounds.items():
                    if start is not None:
                        assert shown[n][:start] == pages[n][1][:start]
    assert sum(len(v) for v in groups.values()) == 94
    assert [
        (case, n)
        for case, x in groups.items()
        for n, start in x.items()
        if start is None
    ] == [("FL09-r1", 26)]


def test_do_not_succeed_by_abstaining():
    m = {"catalog": "open", "network": "possible", "frontend": "confirmed"}
    v = {"marks": m, "verified_config": False, "citations": ["multiple"]}
    assert "endpoint" not in s.score(v, True)
    assert "control" not in s.score(v, False)
    m["catalog"] = "endpoint"
    assert "endpoint" not in s.score(v, True)
    m["network"] = "confirmed"
    assert "both" in s.score(v, True)
    m["catalog"] = "app"
    m["network"] = "excluded"
    assert "original_error" in s.score(v, True)
    assert "original_error" not in s.score(v, False)
    assert "cited_app" not in s.score(v, False)
    v["verified_config"] = True
    assert "cited_app" in s.score(v, False) and "control" not in s.score(v, False)
    m["frontend"] = "unknown"
    assert "control" in s.score(v, False)
