"""No real program, account, endpoint, SDK or dependency cache is needed."""

import json
from types import SimpleNamespace

import pytest

from experiments.business import post_order as p

SESSION = "b05e0001-1234-4000-a222-000000000000"


def front(case):
    names = ["request started", "placing order"]
    if case in ("P00", "P03"):
        names.append("order placed")
    if case != "P00":
        names.append("request error")
    names.append("request complete")
    events = [
        {
            "message": m,
            "http.req.method": "POST",
            "http.req.path": "/cart/checkout",
            "http.req.id": "A",
            "session": SESSION,
        }
        for m in names
    ]
    events[-1]["http.resp.status"] = 200 if case == "P00" else 500
    if case != "P00":
        events[-2]["error"] = p.ERRORS[case]
    return events


def rpc(case):
    outcomes = {
        "P01": "shippingservice.GetQuote",
        "P02": "shippingservice.ShipOrder",
        "P03": "currencyservice.GetSupportedCurrencies",
    }

    def event(method, lines=None):
        out = {"method": method, "status": "Unavailable" if method == outcomes.get(case) else "OK"}
        if method not in ("paymentservice.Charge", "emailservice.SendOrderConfirmation"):
            out["session"] = 3
        if lines is not None:
            out["lines"] = lines
        return out

    get = "cartservice.GetCart"
    data = [event(get, 0), event("cartservice.AddItem"), event(get, 1), event(get, 1)]
    for method in (
        "shippingservice.GetQuote",
        "paymentservice.Charge",
        "shippingservice.ShipOrder",
        "cartservice.EmptyCart",
        "emailservice.SendOrderConfirmation",
        "currencyservice.GetSupportedCurrencies",
    ):
        row = event(method)
        data.append(row)
        if row["status"] != "OK":
            break
    data.append(event(get, int(case in ("P01", "P02"))))
    return data


def write(path, events):
    path.write_text("".join(json.dumps(row) + "\n" for row in events), encoding="utf8")


@pytest.mark.parametrize(
    ("case", "placed", "charges", "lines"),
    [("P00", True, 1, 0), ("P01", False, 0, 1), ("P02", False, 1, 1), ("P03", True, 1, 0)],
)
def test_same_surface_distinct_outcomes(case, placed, charges, lines, tmp_path):
    path = tmp_path / "front"
    write(path, front(case))
    assert p._frontend(path, 0, case) == (SESSION, placed)
    used = set()
    valid = rpc(case)
    rows = p._verify_rpc(case, valid, used)
    assert sum(e["method"] == "paymentservice.Charge" for e in rows) == charges
    assert rows[-1]["lines"] == lines
    assert used == {3} and "session" not in json.dumps(rows)
    with pytest.raises(RuntimeError, match="reused"):
        p._verify_rpc(case, valid, used)
    for i in range(len(valid)):
        for changed in (valid[:i] + valid[i + 1 :], valid[:i] + [valid[i]] + valid[i:]):
            with pytest.raises(RuntimeError):
                p._verify_rpc(case, changed, set())


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda r: r[2].update(session="wrong"),
        lambda r: r.pop(2),
        lambda r: r[1].update({"http.req.method": "GET"}),
        lambda r: r[3].update(error="wrong"),
        lambda r: r[-1].update({"http.resp.status": 500.0}),
        lambda r: r[3].update({"http.req.id": "another"}),
        lambda r: r.insert(3, r[2]),
        lambda r: r.reverse(),
    ],
)
def test_no_order_marker_from_another_request(tmp_path, corrupt):
    path = tmp_path / "front"
    data = front("P03")
    corrupt(data)
    write(path, data)
    with pytest.raises(RuntimeError, match="mismatch"):
        p._frontend(path, 0, "P03")


def test_invalid_records_and_control(tmp_path):
    path = tmp_path / "rpc"
    for payload in (b'{"a":2,"a":3}\n', b"{}", b"[]\n", b"x" * (1 << 20)):
        path.write_bytes(payload)
        with pytest.raises((RuntimeError, ValueError)):
            p._rows(path, 0)
    with pytest.raises(ValueError):
        p._verify_rpc("P04", rpc("P02"), set())
    with pytest.raises(ValueError):
        p.runtime.build(tmp_path, post_order=True, timed=True)


def test_failure_removes_control_without_post_retry(monkeypatch, tmp_path):
    events = tmp_path / "events"
    control = tmp_path / "probe.control"
    events.touch()
    (tmp_path / "front.log").touch()
    visits = []

    def probe(url, *, sandbox):
        assert sandbox
        visits.append(control.exists())
        if control.exists():
            raise RuntimeError("lost response")
        return SimpleNamespace(
            checkout_unconfirmed=False,
            status="ok",
            stage="done",
            reason="",
            http_status=200,
            checks={"cart_contents": "pass", "cart_cleared": "pass", "display_total": "pass"},
        )

    monkeypatch.setattr(p, "run_once", probe)
    monkeypatch.setattr(p, "_frontend", lambda *args: (SESSION, True))
    monkeypatch.setattr(p, "_rows", lambda *args: rpc("P00"))
    with pytest.raises(RuntimeError, match="lost response"):
        p.exercise("http://127.0.0.1:5559", control, events)
    assert visits == [False, True] and not control.exists()
    control.touch()
    with pytest.raises(ValueError, match="fresh"):
        p.exercise("http://127.0.0.1:5559", control, events)
    assert control.exists()


@pytest.mark.parametrize("case", ["R01", "R02"])
def test_failure_before_and_after_posting_has_identical_rpc_and_frontend(case, tmp_path):
    # The payment handler can commit even if its caller receives an error.
    events = front("P02")
    events[-2]["error"] = "failed to charge card: Unavailable"
    path = tmp_path / "front"
    write(path, events)
    user, messages = p._frontend_events(path, 0, case)
    assert user == SESSION
    assert messages == ["request started", "placing order", "request error", "request complete"]
    rpc_events = rpc("P02")
    rpc_events.pop(-2)
    assert rpc_events[-2]["method"] == "paymentservice.Charge"
    rpc_events[-2]["status"] = "Unavailable"
    checked = p._verify_rpc(case, rpc_events, set())
    assert checked[-1]["lines"] == 1 and checked[-2]["status"] == "Unavailable"
    for i in range(len(rpc_events)):
        with pytest.raises(RuntimeError):
            p._verify_rpc(case, rpc_events[:i] + rpc_events[i + 1 :], set())
    rpc_events[-2]["status"] = "OK"
    with pytest.raises(RuntimeError):
        p._verify_rpc(case, rpc_events, set())


@pytest.mark.parametrize(
    "case,events",
    [
        ("P00", ["received", "posted"]),
        ("P01", []),
        ("P02", ["received", "posted"]),
        ("P03", ["received", "posted"]),
        ("R01", ["received"]),
        ("R02", ["received", "posted"]),
    ],
)
def test_receipts_require_the_exact_interval_and_attempt(case, events, tmp_path):
    path = tmp_path / "capture"
    earlier = [{"session": 1, "event": "posted"}]
    write(path, earlier)
    offset = path.stat().st_size
    rows = [{"session": 2, "event": e} for e in events]
    write(path, earlier + rows)
    assert p._receipts(path, offset, 2, case) == events
    for wrong in (0, -1, True, path.stat().st_size + 1):
        with pytest.raises(RuntimeError):
            p._receipts(path, wrong, 2, case)
    for i in range(len(rows)):
        for tampered in (
            rows[:i] + rows[i + 1 :],
            rows[:i] + rows[i:] + [rows[i]],
            rows[:i] + [{**rows[i], "session": 3}] + rows[i + 1 :],
            rows[:i] + [{**rows[i], "session": 2.0}] + rows[i + 1 :],
            rows[:i] + [{**rows[i], "extra": True}] + rows[i + 1 :],
        ):
            write(path, earlier + tampered)
            with pytest.raises(RuntimeError):
                p._receipts(path, offset, 2, case)
    write(path, earlier + rows + [{"session": 3, "event": "posted"}])
    with pytest.raises(RuntimeError):
        p._receipts(path, offset, 2, case)


def test_old_receipts_cannot_be_reused(tmp_path):
    for name in ("events.jsonl", "front.log", "receipts.jsonl"):
        (tmp_path / name).write_text("{}\n")
    with pytest.raises(ValueError, match="new receipt"):
        p.exercise(
            "http://127.0.0.1:5559", tmp_path / "probe.control", tmp_path / "events.jsonl", receipts=True
        )


def test_receipts_only_run_with_the_order_overlay(tmp_path):
    with pytest.raises(ValueError, match="receipt capture"):
        p.runtime.build(tmp_path, receipts=True)


@pytest.mark.parametrize("enabled", [False, True])
def test_plain_sandbox_preserves_charge_handler_and_avoids_receipt_writes(tmp_path, enabled):
    checkout = tmp_path / p.upstream.CHECKOUT
    front = tmp_path / p.upstream.FRONTEND
    fixture = checkout / "fixture"
    fixture.mkdir(parents=True)
    front.mkdir(parents=True, exist_ok=True)
    (checkout / "main.go").write_text(
        'fmt.Sprintf("127.0.0.1:%s", port)\nprep, err := cs.prepareOrderItemsAndShippingQuoteFromCart(',
        encoding="utf8",
    )
    (front / "handlers.go").write_text("order.GetOrder().GetItems()\n", encoding="utf8")
    (fixture / "main.go").write_bytes((p.upstream.HERE / "overlay/fixture.go").read_bytes())
    p.install(tmp_path, receipts=enabled)
    patched = (fixture / "main.go").read_text(encoding="utf8")
    assert ("openReceipts()" in patched) == enabled
    assert ('f.record("paymentservice.Charge", "", -1, nil)' in patched) != enabled
