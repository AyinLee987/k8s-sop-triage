import pytest

from scripts import column_audit as m


@pytest.fixture(scope="module")
def result():
    return m.verified()["result"]


def test_recovery_and_remaining_no_count(result):
    assert result["advance"]
    assert result["recovered"] == ["FL04-r2", "FL08-r1", "FL08-r3", "FV07-r2"]
    assert result["recovered_questions"] == ["FL04", "FL08", "FV07"]
    for phase in ("early", "full"):
        counts = result[phase]["omitted"]
        assert counts["n"] == 5 and counts["paired"]["D"] == 4
        assert counts["paired"]["b"] == counts["paired"]["E"] == 0
        assert (
            result[phase]["details"]["FL08-r2"]["services"]["cartservice"]["reason"][
                "original"
            ]
            == "no_count"
        )


def test_drop_has_distractors(result):
    for phase, original, other in (("early", 12, 13), ("full", 14, 15)):
        row = result[phase]
        assert row["all"]["paired"]["original"] == row["all"]["paired"]["D"] == original
        assert row["all"]["paired"]["C"] == row["all"]["paired"]["B"] == 0
        assert row["all"]["paired"]["b"] == 1 and row["all"]["paired"]["E"] == 3
        assert row["other"]["drop"]["D"] == other
        assert (
            row["other"]["paired"]["D"]
            == row["all"]["mismatch"]["D"]
            == row["all"]["lost"]
            == 0
        )
        assert (
            row["rows"]["rs"]["C"]
            == row["rows"]["rs"]["D"]
            == row["rows"]["rs"]["original"]
        )
