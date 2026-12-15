"""No real payment messages or clock calibration needed."""

import copy
import json

import pytest
from test_currency_timing import EPOCH_MS, ORDER, logs, stamp
from test_log_coverage import page, record

from triage import payment_review as pr
from triage.trajectory import review

PAY = "paymentservice"


def entries(offset=0):
    orders, charges = [], []
    for k, (t, frac) in enumerate(((110, 900000), (410, 500000), (650, 400000))):
        for j, line in enumerate(logs()[ORDER]):
            at = [t - 7, t + 1, t + 3][j]
            orders.append({**line, "timestamp": stamp(at, frac if j == 1 else 0)})
        for kind, message in (
            ("server", f"PaymentService#Charge invoked with request private-invocation-{k}"),
            ("charge", f"Transaction processed: private-transaction-{k}"),
        ):
            charges.append(
                {
                    "name": f"paymentservice-{kind}",
                    "time": EPOCH_MS + t + offset,
                    "severity": "info",
                    "hostname": "paymentservice-private",
                    "pid": 1,
                    "message": message,
                }
            )
    return orders, charges


def _page(service, rows, **kwargs):
    return page(
        *map(json.dumps, rows),
        pod_name=f"{service}-private",
        start_time=stamp(0),
        end_time=stamp(2000),
        **kwargs,
    )


def sample(rows=None, **opts):
    co, ps = rows or entries()
    return record([_page(ORDER, co, **opts)], [_page(PAY, ps)])


def inspect(raw):
    return pr.inspect(raw, review(raw))


def test_comparison_uses_both_logs_reports_uncertainty_and_never_prints_private_fields():
    raw = sample()
    before = copy.deepcopy(raw)
    data = inspect(raw)
    assert not data["rpc_linked"]
    (result,) = data["comparisons"]
    assert result["state"] == "compare"
    assert result["visible_from"] == 3
    assert result["peak"] == 3
    assert result["processed_over"] == result["invoked_over"] == 1
    assert result["offset_ns"] == [-7_999_999, 1_400_000]
    assert result["cap_offset_ns"] == [-599_999, 1_400_000]
    assert result["maximum_ns"]["aligned"]["processed"] == [900_001, 1_900_000]
    assert result["maximum_ns"]["within_one_ms"]["invoked"] == [0, 2_900_000]
    assert result["pairs"][0] == {
        "order_start": 1,
        "charge": 1,
        "order_to_success_ns": 8_900_000,
        "from_invoked_ns": 1_900_000,
        "from_processed_ns": 1_900_000,
    }
    text = pr.markdown(data)
    assert "第 3 轮" in text and "0.900001 至 1.9" in text
    for marker in ("private", "2027-", str(EPOCH_MS)[:10], "03:04:", "example.invalid"):
        assert marker not in text + json.dumps(data)
    assert raw == before


def test_a_large_clock_shift_is_not_evidence_of_a_transport_delay():
    data = inspect(sample(entries(1000)))
    (c,) = data["comparisons"]
    assert c["state"] == "shifted" and c["peak"] == 3
    assert c["offset_ns"][1] < -990_000_000
    assert "pairs" not in c and "maximum_ns" not in c
    assert "跳过延迟比较" in pr.markdown(data)


def test_all_page_pairs_and_their_visibility_are_retained_even_if_a_fit_is_inconvenient():
    co, ps = entries()
    _, shifted = entries(1000)
    data = inspect(record([_page(ORDER, co), _page(PAY, shifted)], [_page(PAY, ps)]))
    assert [(c["visible_from"], c["state"]) for c in data["comparisons"]] == [(2, "shifted"), (3, "compare")]


@pytest.mark.parametrize(
    "field,value",
    [
        ("time", True),
        ("time", EPOCH_MS - 1),
        ("pid", False),
        ("pid", 4),
        ("name", "paymentservice-other"),
        ("severity", "error"),
        ("hostname", "paymentservice-other"),
        ("namespace", "other"),
        ("timestamp", stamp(0)),
        ("pod", "paymentservice-other"),
        ("level", "warning"),
        ("container", "sidecar"),
        ("message", "error"),
    ],
)
def test_an_inconsistent_payment_page_does_not_support_a_comparison(field, value):
    rows = entries()
    rows[1][1][field] = value
    assert inspect(sample(rows)) is None


def test_interleaved_or_truncated_orders_and_ambiguous_echoes():
    co, ps = entries()
    co[1], co[3] = co[3], co[1]
    assert inspect(sample((co, ps))) is None
    assert inspect(sample(filter="null")) is None
    co, ps = entries()
    assert inspect(sample((co[1:], ps))) is None
    data = inspect(sample((co[1:], ps), omitted=1))
    assert data["comparisons"][0]["pairs"][0]["order_start"] == 3
    assert inspect(sample((co[:-1], ps))) is None
    raw = sample()
    trace = review(raw)
    trace["events"][0]["service"] = PAY
    assert not pr.inspect(raw, trace)


def test_tied_alignment_and_anchors_do_not_select_among_competing_orders():
    co, ps = entries()
    for i in range(3):
        co[i + 6]["timestamp"] = stamp((703, 711, 713)[i])
    data = inspect(sample((co, ps[:4])))
    (c,) = data["comparisons"]
    assert c["state"] == "tied" and c["peak"] == 2 and c["ties"] == 2
    assert "pairs" not in c and "未选定" in pr.markdown(data)
