"""R291. Check projection against the archived pages and intervention plans."""

import pytest

from scripts import probe_candidates_inputs as p


@pytest.fixture(scope="module")
def observed():
    return p.groups()


def test_closed_inputs(observed):
    assert observed.keys() == {"checkout100", "checkout25", "currency1", "currency2"}
    for name, cases in observed.items():
        is_checkout = name.startswith("checkout")
        assert len(cases) == len({c["id"] for c in cases}) == (22 if is_checkout else 5)
        for case in cases:
            assert case.keys() == {"id", "target", "rows"}
            services = "".join(r["service"] for r in case["rows"])
            assert services == ("DTPXQL" if is_checkout else "AB")
            assert case["target"] is None or case["target"] in services
            for row in case["rows"]:
                assert row.keys() == {
                    "service",
                    "status",
                    "success",
                    "slow",
                    "failed",
                    "unknown",
                }
                assert row["status"] == "ok"
                assert row["failed"] == row["unknown"] == 0


def test_checkout_matches_two_pages_on_the_correct_route(observed):
    data = p.h.get(p.checkout.FILE)["windows"]
    for group, bucket in (("checkout100", "le"), ("checkout25", "le25")):
        cases = observed[group]
        for i, window in enumerate(data):
            a, b = cases[2 * i : 2 * i + 2]
            assert a["id"] == f"{i + 1:02}A"
            assert b["id"] == f"{i + 1:02}B"
            # A and B have distinct catalog and checkout probes.
            for case, physical, targets in (
                (a, "ATPXQL", {"D": "D", "L": "L", "T": "T"}),
                (b, "BTPXQM", {"M": "L", "T": "T"}),
            ):
                assert case["target"] == targets.get(window["delay"])
                for row, key in zip(case["rows"], physical, strict=True):
                    before, after = [
                        window[phase]["values"][key] for phase in ("before", "after")
                    ]
                    assert row["success"] == after["success"] - before["success"]
                    assert row["slow"] == row["success"] - (
                        after[bucket] - before[bucket]
                    )
            for r, s in zip(a["rows"], b["rows"], strict=True):
                if r["service"] in p.SHARED:
                    assert r == s and r is not s
    for low, high in zip(observed["checkout25"], observed["checkout100"], strict=True):
        assert (low["id"], low["target"]) == (high["id"], high["target"])
        for r, s in zip(low["rows"], high["rows"], strict=True):
            assert r is not s and r["slow"] >= s["slow"]


def test_currency_uses_entry_plan_and_probe_not_tcp(observed):
    for batch, windows in enumerate(p.h.get(p.currency.FILE), 1):
        for case, window in zip(observed[f"currency{batch}"], windows, strict=True):
            assert case["id"] == f"{window['stage']:02}"
            assert case["target"] == window["delay"]
            for r in case["rows"]:
                a, b = [window[t]["values"][r["service"]] for t in ("before", "after")]
                assert r["success"] == b["success"] - a["success"]
                assert r["slow"] == r["success"] - (b["le"] - a["le"])


@pytest.mark.parametrize(
    ("failed", "unknown", "n", "status"),
    [(2, 0, 7, "failed"), (0, 1, 7, "unknown"), (0, 0, 3, "short")],
)
def test_do_not_convert_ineligible_rows_to_fast(failed, unknown, n, status):
    r = p._row("B", n, failed, unknown, 1)
    assert r["success"] == n - unknown
    assert r["failed"] == failed and r["unknown"] == unknown
    assert r["status"] == status and r["slow"] is None


@pytest.mark.parametrize(
    "values", [(7, 0, 0, 8), (7, 0, 8, 1), (6, -1, 0, 1), (6, 0, False, 1)]
)
def test_reject_inconsistent_deltas(values):
    with pytest.raises(ValueError):
        p._row("A", *values)


@pytest.mark.parametrize("digest", ["CHECKOUT", "CURRENCY"])
def test_snapshot_check(monkeypatch, digest):
    monkeypatch.setattr(p, digest, "0" * 64)
    with pytest.raises(ValueError, match="changed public observations"):
        p.groups()


def test_original_replays_reject_changed_interventions():
    checkout = p.h.get(p.checkout.FILE)
    checkout["windows"][0]["delay"] = "D"
    with pytest.raises(ValueError):
        p._checkout(checkout)
    currency = p.h.get(p.currency.FILE)[0]
    currency[0]["delay"] = "A"
    with pytest.raises(ValueError):
        p._currency(1, currency)
