import pytest

from scripts import probe_retention_result as result


def test_origin_is_a_reference_check_not_a_diagnosis():
    early = {"q": {"kept": 2}}
    full = {"q": {"usable": [1, 3], "kinds": ["events", "logs", "pods"]}}
    probes = {
        "q": {
            "rows": [
                {"service": "a", "status": "ok", "slow": 0},
                {"service": "b", "status": "failed", "slow": None},
            ]
        }
    }

    def origin(n):
        return result.origin("a", n, "q", early, full, probes)

    assert origin(1) == ("early", "events")
    assert origin(3) == ("added", "pods")
    with pytest.raises(ValueError):
        origin(2)
    assert origin(101) == ("panel", "duration")
    assert origin(102) == ("panel", "other_service")
    assert result.origin("b", 102, "q", early, full, probes) == ("panel", "failure")


def test_replay_includes_all_judgments_and_original_reference_controls():
    data = result.verified()
    assert data["cost"]["calls"] == 44
    plan = result.r.verified()
    assert sum(x["total"] for x in plan["full"].values()) == 286
    for k, row in data["choices"].items():
        assert set(row) == set(result.score.SLOTS)
        for code, items in data["refs"][k].items():
            if items is None:
                assert row[code] is None
                continue
            assert [r[0] for r in items] == row[code]
            if code.startswith("E"):
                assert all(r[2] != "added" for r in items)
    assert data["scores"]["arms"]["C"]["exact"] == 5
