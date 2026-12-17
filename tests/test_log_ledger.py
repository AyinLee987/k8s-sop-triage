"""The correction signal is scoped to counts and latency, never a supplied verdict."""

import pytest
from test_log_revision import _rows

from experiments.log_sample import ledger, revision


def test_status_and_ties_in_one_visible_page():
    rows = [(5, "O", 200, 180), (8, "O", 302, 179), (10, "P", 302, 180), (12, "P", 500, 200)]
    assert ledger.totals(rows) == [3, 2, 1, 1, 2, 179.5, 200]
    assert ledger.totals([]) == [0, 0, 0, 0, 0, None, None]
    assert ledger.totals([(1, "P", 200, 12)]) == [0, 0, 0, 0, 0, None, 12]


@pytest.mark.parametrize("index", range(10))
def test_only_mismatched_numeric_names_are_shown(index):
    rows = [(7, "O", 500, 881), (9, "P", 201, 224)]
    answer = ledger.totals(rows) + ["T", "U", 9]
    answer[index] = "private"
    hint = ledger.review({"A": rows}, {"A": answer}, True)
    assert hint == ledger.CHECK + ledger.EXTRA + ("A " + ledger._FIELDS[index] if index < 7 else "无") + "\n"
    assert not any(x in hint for x in ("private", "881", "224"))
    assert ledger.review({"A": rows}, {"A": answer}, False) == ledger.CHECK


def test_booleans_are_not_counts_and_null_is_not_zero():
    assert not ledger.matches(True, 1, 0)
    assert not ledger.matches(False, 0, 5)
    assert ledger.matches(5.0, 5, 5)
    assert not ledger.matches(0, None, 5)


def test_duplicate_ids_are_not_presented_as_two_orders():
    rows = _rows()
    rows[4][revision.ID] = rows[0][revision.ID]
    with pytest.raises(ValueError):
        ledger._project(rows)


def test_disclosures_are_limited_to_line_role_status_and_duration():
    rows = _rows()
    rows[1][revision.EVENT] = "request error"
    rows[2][revision.PATH] = "/cart/checkout"
    rows[3][revision.METHOD] = "POST"
    rows[3][revision.PATH] = "/cart/checkout"
    observed = ledger._project(rows)
    assert observed[:3] == [(1, "P", 200, 0), (3, "P", 200, 20), (4, "O", 200, 30)]
    page = ledger.sheet({"A": observed})
    assert "/cart/checkout" not in page and "Q100" not in page
    assert ledger.digest([{"A": observed}]) != ledger.digest([{"A": observed[1:]}])
