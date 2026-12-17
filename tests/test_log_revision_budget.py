"""Independent enumeration of existing visible evidence with synthetic projected pages."""

from itertools import product
from random import Random

import pytest
from test_log_revision import _rows

from experiments.log_sample import revision as lab
from experiments.log_sample import revision_budget as budget


def _facts(rows, indexes):
    visible = set(range(len(rows) - 10, len(rows))) | set(indexes)
    done = {i for i in visible if rows[i][lab.EVENT] == "request complete"}
    errors = {i for i in visible if rows[i][lab.EVENT] == "request error"}
    failures = {i for i in done if rows[i][lab.STATUS] >= 400}
    buckets = {
        (rows[i][lab.METHOD], rows[i][lab.PATH], rows[i][lab.STATUS], rows[i][lab.MS] >= 180) for i in done
    }
    peak = min(done, key=lambda i: (-rows[i][lab.MS], i), default=None)
    return buckets, failures | errors, peak


@pytest.mark.parametrize(("mode", "cap"), list(product("PDTX", (0, 1, 43, 91, 205, 4096))))
def test_do_not_lose_status_latency_groups_errors_or_old_peak(mode, cap, monkeypatch):
    monkeypatch.setattr(lab, "CAP", cap)
    rng = Random(24019)
    for n in (11, 12, 15, 20, 26, 31, 47, 92):
        for limit in budget._LIMITS:
            rows = _rows(n)
            for row in rows:
                row[lab.EVENT] = rng.choice(("request complete",) * 5 + ("request error", "request started"))
                row[lab.METHOD] = rng.choice(("GET", "POST"))
                row[lab.PATH] = rng.choice(("/", "/cart", "/cart/checkout"))
                if row[lab.EVENT] == "request complete":
                    row[lab.STATUS] = rng.choice([200, 201, 302, 404, 500])
                    row[lab.MS] = rng.choice([0, 150, 179, 180, 181, 500])
                else:
                    del row[lab.STATUS], row[lab.MS]
            earlier = lab.pick(rows, mode, False, limit=limit)
            later = budget.guarded(rows, mode, limit)
            assert len(earlier) <= len(later) <= limit and len(lab._display(rows, later).encode()) <= cap
            assert tuple(sorted(set(later))) == later and all(0 <= i < n - 10 for i in later)
            before, errs, peak = _facts(rows, earlier)
            after, kept, latest = _facts(rows, later)
            assert before <= after and errs <= kept
            if peak is not None:
                assert latest is not None and (-rows[latest][lab.MS], latest) <= (-rows[peak][lab.MS], peak)
            if mode == "X":
                assert not later


def test_reserving_the_first_route_can_drop_the_only_slow_order_and_the_slowest_line():
    rows = _rows(21)
    rows[7].update({lab.METHOD: "POST", lab.PATH: "/cart/checkout", lab.MS: 901})
    result = budget.compare(rows, "T", 1)
    assert result["reserve_loss"] == result["reserve_peak_loss"] == 1
    assert result["protected_loss"] == result["protected_peak_loss"] == 0


def test_exact_failed_pair_before_adding_a_different_route():
    rows = _rows(23)
    rows[11].update({lab.EVENT: "request error", lab.ID: rows[12][lab.ID]})
    rows[12][lab.STATUS] = 500
    assert budget.guarded(rows, "P", 2) == (11, 12)


@pytest.mark.parametrize("bad", [-1, 0, False, True, 1.0, None, 21, "20"])
def test_row_limits_are_explicit_and_bounded(bad):
    with pytest.raises(ValueError):
        budget.guarded(_rows(), "D", bad)
