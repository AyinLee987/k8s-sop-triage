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
