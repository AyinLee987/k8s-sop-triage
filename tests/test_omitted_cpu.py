import pytest

from scripts import omitted_cpu as t


@pytest.mark.parametrize(
    ("endpoints", "expected"),
    [
        ([-198, -1], "verified"),
        ([-199, -1], "before_start"),
        ([-200, 0], "before_start"),
        ([-195, 1], "late"),
        (None, "no_common_end"),
        (t.counters.MISALIGNED, "no_common_end"),
    ],
)
def test_time_guard(endpoints, expected):
    item = {"hits": 2, "periods": 40, "bound": True, "endpoints_ms": endpoints}
    assert t.window(item, -200, 1) == expected


def test_missing_endpoint_is_only_a_broad_lead():
    rev = {"state": "lower", "drop": True, "pod": 25, "server": 25, "active": True}
    item = {"hits": 2, "periods": 90}
    x = t.candidate(True, rev, item, "no_common_end")
    assert x["W"] and not x["M"] and x["T"] is None
    assert t.candidate(True, rev, item, "verified")["M"]
    assert not t.candidate(True, rev, {**item, "hits": 0}, "verified")["M"]


def test_do_not_infer_a_limit_drop_from_a_missing_old_version():
    rev = {"state": "no_previous", "active": True, "server": 30, "pod": 30}
    x = t.candidate(False, rev, None, "unmeasured")
    assert x["cap"] and x["D"] is None and not x["W"] and not x["M"]


def test_order_and_integrity():
    p = t.verified()
    assert len(p["cases"]) == 11
    for k, row in p["when"].items():
        assert row["ready_request"] == max(row["requests"].values())
        assert (
            row["opened_ms"] <= row["worker_ms"] <= row["first_ms"] <= row["encoded_ms"]
        )
        assert len(p["cases"][k]) == 15
