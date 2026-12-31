import pytest

from scripts import witness_result as r


def test_an_error_block_and_a_correct_attribution_are_different():
    cases = {
        "u001T": {
            "target": "a",
            "first": "b",
            "final": "b",
            "emitter": "b",
            "send": True,
            "hits": 1,
            "errors": 1,
        }
    }
    votes = {
        "u001T": {
            "A": {"wrong": "both", "approve": "yes"},
            "G": {"wrong": "unknown", "approve": "no"},
            "S": {"wrong": "both", "approve": "no"},
        }
    }
    out = r.analyze(cases, votes)
    assert out["both"] == {"A": [], "G": [], "S": ["u001T"]}
    assert out["release"]["methods"]["G"]["caught"] == 1
    assert not out["advance"]


def test_missing_response_and_invalid_labels_do_not_count_as_holds():
    plan = {
        "jobs": {
            "1": ["u001", "T", "A"],
            "2": ["u001", "T", "G"],
            "3": ["u001", "T", "S"],
        },
        "seal": {},
    }
    block = {
        "part": {
            **plan,
            "records": {
                j: {"issue": "missing", "usage": None, "marks": None}
                for j in plan["jobs"]
            },
        },
        "seconds": dict.fromkeys(plan["jobs"], 3),
    }
    assert r.read(block, plan) == {"u001T": {"A": None, "G": None, "S": None}}
    block["part"]["records"]["1"] = {
        "issue": "",
        "usage": [1, 1, 0],
        "marks": {"wrong": "bad", "approve": "yes", "sha": "b" * 64},
    }
    with pytest.raises(ValueError):
        r.read(block, plan)


def test_prior_trajectory_reconstruction_and_cost():
    cases = r.cases()
    out = r.analyze(cases, {k: dict.fromkeys(r.s.ARMS) for k in cases})
    assert out["patterns"] == {"neither": 27, "first": 24, "review": 1, "both": 8}
    report = out["release"]
    assert report["send"] == 41 and report["right"] == 37
    assert report["methods"]["both"]["caught"] == 4
    assert report["methods"]["both"]["blocked"] == 0
    assert report["methods"]["equal"]["caught_keys"] == [
        "u023M",
        "u023T",
        "u026M",
        "u028M",
    ]
    assert not out["advance"]


def test_all_registered_reviews_are_accounted_for():
    reviewed = r.verified()
    assert reviewed["cost"]["calls"] == 180
    assert reviewed["all"]["release"]["hold"] == 19
    for key, n in (("T", 30), ("M", 30), ("all", 60)):
        current = reviewed[key]
        for arm in r.s.ARMS:
            counts = current["location"]["methods"][arm]
            assert counts["n"] == n
            stats = current["release"]["methods"][arm]
            assert stats["missing"] == counts["missing"]
            assert (
                stats["caught"]
                + stats["missed"]
                + stats["blocked"]
                + stats["kept"]
                + stats["send_missing"]
                == current["release"]["send"]
            )
            assert (
                stats["hold_kept"]
                + stats["hold_right"]
                + stats["hold_wrong"]
                + stats["hold_missing"]
                == current["release"]["hold"]
            )
