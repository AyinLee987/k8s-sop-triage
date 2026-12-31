import pytest

from scripts import liveness_trace
from scripts import pod_window_result as result


def test_original_double_faults_were_both_named():
    claims = result.originals()
    assert claims["FL04"] == [
        [["productcatalogservice"], "primary", "network"],
        [["frontend"], "secondary", "cpu"],
    ]
    assert claims["FL08"] == [
        [["recommendationservice"], "primary", "network"],
        [["cartservice"], "secondary", "cpu"],
    ]


def test_better_repeatability_need_not_mean_more_correct_answers():
    report = result.verified()
    truth = result.s.r.s.labels(report["refs"])
    scores = report["scores"]
    assert scores["recovered"] == [] and not scores["advance"]
    assert scores["changes"]["P"]["stable"]["extra"] == [["FL07", "cartservice"]]
    for arm, counts in zip("LPW", [(7, 6, 6), (7, 9, 7), (8, 8, 8)], strict=True):
        right = [
            {
                k
                for k, votes in report["refs"].items()
                if set(votes[arm + i]) == truth[k].keys()
            }
            for i in "12"
        ]
        assert (len(right[0]), len(right[1]), len(right[0] & right[1])) == counts
        assert scores["arms"][arm]["n"] == counts[-1]


def test_render_original_fields():
    report = result.verified()
    cases = liveness_trace.frames()
    assert len(cases) == 11 and report["cost"]["calls"] == 66
    for k, row in cases.items():
        group = row["window"]
        assert set(group["rules"]) == {"L_all", "L_rank", "P_all", "P_rank"}
        for code, vote in group["votes"].items():
            assert (None if vote is None else dict(vote)) == report["refs"][k][code]
            for _, n in vote or ():
                if n >= 201:
                    assert code[0] in "PW"
                    assert group["rows"][n - 201]["service"] in result.p.inp.NAMES
            for name, n in vote or ():
                if n < 201:
                    assert f"{n}/{name}" in row["sources"]


def test_reference_names_can_differ():
    rows = {"a": [{"service": "frontend"}]}
    refs = {"a": {"W1": {"cartservice": 201}, "L1": {}, "P1": None}}
    assert result.references(refs, rows) == {
        "P": [],
        "W": [["a", "W1", "cartservice", 201, "frontend"]],
    }
    with pytest.raises(ValueError):
        result.references({"a": {"L2": {"frontend": 201}}}, rows)


def test_wrong_variant_cannot_borrow_window_rows(monkeypatch):
    s = result.s
    plan = s.verified()
    monkeypatch.setattr(s.p.intake, "values", lambda *args: {"FL04": {}})
    monkeypatch.setattr(
        s.p.intake.feedback,
        "marks",
        lambda part: [(("FL04", "L2"), {"refs": {"frontend": 201}})],
    )
    with pytest.raises(ValueError):
        s.votes({"part": {}}, plan)
