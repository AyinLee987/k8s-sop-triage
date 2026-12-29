import pytest

from scripts import rpc_bucket_review as v
from scripts import rpc_bucket_review_score as sc


def test_balanced_isolation():
    data = v.run.material()
    assert set(v.jobs("direct")) == set(v.jobs("bins"))
    assert len(set(v.jobs("direct"))) == 60
    for slot, stage in v.jobs("direct"):
        i, first = v.t.design()[slot]
        record = data[i - 1]
        pages = v.t.pages(record, first)
        for arm in v.ARMS:
            msg = v.prompt(record, first, stage, "uniqueText", arm)
            assert msg.count("uniqueText") == 1
            assert v.t.LAST not in msg
            assert ("互斥档" in msg) == (arm == "bins")
            for j, page in enumerate(pages, 1):
                assert (page in msg) == (j <= stage)
    assert (
        v.bins(384, {50: 310, 100: 279, 250: 265})
        == "≤50 有 74 笔，(50,100] 有 31 笔，(100,250] 有 14 笔，>250 有 265 笔"
    )


def test_prior_alert_suppresses_only_first_credit():
    results = [
        {
            "error": key in sc.POSITIVES,
            "linked": key in sc.POSITIVES,
            "change": False,
            "cost": [100, 10, 4],
        }
        for key in v.jobs("direct")
    ]
    direct = sc.export(results, "direct", sc.POSITIVES)
    assert sc.stop(sc.score(direct))
    extra = direct[5][1]
    extra[:2] = True, True
    report = sc.score(direct)
    assert report["target_flags"] == 3 and report["other_flags"] == 1
    assert report["first_step"] == report["strict"] == 2
    assert not sc.stop(report)
    direct[12][2][2] = True
    assert sc.score(direct)["strict"] == 1
    assert sc.score(direct)["change"] == 1
    with pytest.raises(ValueError):
        sc.summarize({"direct": direct})
    extra[3] = True
    with pytest.raises(ValueError):
        sc.validate(direct)


def test_quotes_need_evidence():
    results = [
        {"error": True, "linked": False, "change": False, "cost": [100, 10, 4]}
        for _ in v.jobs("direct")
    ]
    with pytest.raises(ValueError):
        sc.export(results, "direct", sc.POSITIVES)


def test_verified_review_counts():
    report = sc.summarize(sc.h.get(sc.FILE))
    assert report["direct"] == {
        "target_flags": 3,
        "other_flags": 1,
        "unique_quotes": 4,
        "first_step": 3,
        "strict": 3,
        "change": 0,
        "cost": [559473, 19968, 8764],
    }
    assert report["bins"] == {
        "target_flags": 3,
        "other_flags": 0,
        "unique_quotes": 3,
        "first_step": 3,
        "strict": 3,
        "change": 0,
        "cost": [566253, 66560, 9930],
    }
    assert not sc.stop(report["direct"])
