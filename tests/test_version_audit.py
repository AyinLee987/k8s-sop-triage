import pytest

from scripts import version_audit as v


@pytest.fixture(scope="module")
def audit():
    return v.verified()


def test_consistency_with_first_qualifying_snapshot(audit):
    assert {k: [s] for k, s in audit["first_joins"].items()} == audit["last_joins"]
    assert len(audit["first_joins"]) == 14
    assert audit["result"]["full"]["all"]["original"] == 14
    assert audit["result"]["early"]["all"]["original"] == 12


def test_template_join_requires_more_than_identity(audit):
    result = audit["result"]
    assert not result["advance"] and not result["recovered"]
    for phase in ("early", "full"):
        scores = result[phase]
        assert scores["omitted"]["n"] == 5
        assert scores["omitted"]["reasons"]["excerpt"] == {
            "missing_rs": 4,
            "no_original": 1,
        }
        assert scores["other"]["original"] == 0
        assert (
            scores["all"]["shared"]
            == scores["all"]["excerpt"]
            == scores["all"]["clean"]
            == 0
        )
        assert scores["all"]["original"] == scores["all"]["incomplete"]
        assert scores["all"]["lost"] == scores["all"]["new_mismatch"] == 0
        for counts in scores["rows"].values():
            assert (
                counts["original"]
                == counts["clean"]
                > counts["shared"]
                == counts["excerpt"]
            )
