import pytest

from scripts import status_archive as a


@pytest.mark.parametrize(
    "dtype,missing,legacy",
    [("Int64", None, 0), ("float64", float("nan"), 1), ("object", "not-a-number", 1)],
)
def test_missingness_can_change_legacy_results_if_reader_dtype_changes(
    dtype, missing, legacy
):
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame(
        {
            "serviceName": ["a"] * 4,
            "operationName": ["site/Check"] * 4,
            "startTime": [0, 1, 1000000, 2000000],
            "duration": [500, 500, 500, 500],
            "statusCode": pd.Series([0, 200, missing, 4], dtype=dtype),
        }
    )
    result = a.counts(frame, 1)
    assert result["A"][0][3] == [2, 1 + legacy, 1]
    assert result["B"][0][3] == [2, 1, 1]
    after = result["counts"][1]
    assert after["unknown"] == 1
    assert after["missing"] == int(dtype != "object")
    assert after["codes"] == [[4, 1]]
    assert after["explicit"] == 1
    assert after["legacy"] == 1 + legacy


def test_no_valid_status_anywhere_retains_unknown_not_zero():
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame(
        {
            "serviceName": ["s", "s"],
            "operationName": ["health/Check"] * 2,
            "startTime": [0, 1000000],
            "duration": [30, 40],
            "statusCode": pd.Series([None, None], dtype="Int64"),
        }
    )
    result = a.counts(frame, 1)
    assert result["A"] == result["B"]
    assert result["A"][0][2:4] == [[1, None, 1], [1, None, 1]]


def test_original_tie_order_preserved_when_error_counts_match():
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame(
        {
            "serviceName": ["B", "A"] * 2,
            "operationName": ["health/Check"] * 4,
            "startTime": [0, 1, 1000000, 1000000],
            "duration": [1, 1, 1, 1],
            "statusCode": pd.Series([0, 200, 399, 200], dtype="Int64"),
        }
    )
    before = a.counts(frame, 1)
    assert before["A"] == before["B"]
    assert [row[0] for row in before["A"]] == ["B", "A"]
