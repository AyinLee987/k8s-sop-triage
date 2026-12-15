"""Single-task replay controls. No network, Go, .NET or Locust needed."""

from __future__ import annotations

import json

import pytest

from experiments.business import journey as j
from experiments.business.overlay import journey_client


def event(name, status="OK", count=None):
    row = {"method": name, "status": status}
    if name.startswith(("cartservice.", "journey.")):
        row["session"] = 7
    if count is not None:
        row["lines"] = count
    return row


def money(kind, n):
    return {"kind": kind, "currency": "USD", "units": n // 100, "nanos": n % 100 * 10_000_000}


def capture(arm="before_write", *, previous=False, stop=False, reject=False, task="checkout"):
    failure = arm in ("before_write", "after_write", "view_failure")
    submitted = task == "checkout" and not (stop and failure)
    denied = reject and arm == "before_write" and not previous
    count = int(previous) if arm == "before_write" else 2
    frontend = []
    requests = []

    def hit(verb, path, status, ms=4, *, redirect=False):
        row = {"http.req.id": f"private-{len(frontend)}", "http.req.path": path, "http.req.method": verb}
        frontend.append({**row, "message": "request started"})
        if path == "/cart" and verb == "POST":
            frontend.append({**row, "message": "adding to cart", "product": "0PUK6V6EV0", "quantity": 2})
        if path == "/cart/checkout":
            frontend.append({**row, "message": "placing order"})
        frontend.append(
            {**row, "message": "request complete", "http.resp.status": status, "http.resp.took_ms": ms}
        )
        if status != 302:
            requests.append(
                {
                    "route": "/product" if path.startswith("/product/") else path,
                    "status": status,
                    "method": "POST" if redirect else verb,
                    "ms": ms,
                    "error": status == 500,
                }
            )

    hit("GET", "/product/0PUK6V6EV0", 200)
    rpc = [event("cartservice.GetCart", count=int(previous))]
    if arm == "before_write":
        rpc.append(event("journey.before", "Unavailable"))
        hit("POST", "/cart", 500)
    else:
        rpc.append(event("cartservice.AddItem"))
        if arm == "after_write":
            rpc.append(event("journey.after", "Unavailable"))
            hit("POST", "/cart", 500)
        else:
            hit("POST", "/cart", 302)
            if arm == "view_failure":
                rpc.append(event("journey.view", "Unavailable"))
                hit("GET", "/cart", 500, redirect=True)
            else:
                if arm == "view_wait":
                    rpc.append(event("journey.slow"))
                rpc.append(event("cartservice.GetCart", count=1))
                hit("GET", "/cart", 200, 223 if arm == "view_wait" else 3, redirect=True)
    remaining = count
    if submitted:
        rpc.append(event("cartservice.GetCart", count=int(count > 0)))
        hit("POST", "/cart/checkout", 500 if denied else 200)
        if not denied:
            remaining = 0
            rpc.extend(
                [
                    money("charge", 517 * count + 200),
                    event("paymentservice.Charge"),
                    event("cartservice.EmptyCart"),
                ]
            )
            if count:
                rpc.extend(
                    [
                        money("order_unit", 517),
                        {
                            "kind": "order_quantity",
                            "quantity": count,
                            "product": "OLJCESPC7Z" if previous else "0PUK6V6EV0",
                        },
                    ]
                )
            rpc.extend([money("order_shipping", 200), event("emailservice.SendOrderConfirmation")])
    return {"requests": requests, "total_ms": 249}, frontend, rpc, remaining


def trial(monkeypatch, arm="before_write", *, raw=None, reject=False, **kwargs):
    bundle = raw or capture(arm, reject=reject, **kwargs)
    monkeypatch.setattr(j, "_request", lambda *a, **k: bundle)
    return j._trial(None, None, None, "reject_empty" if reject else "as_is", arm, **kwargs)


def test_same_client_and_server_status_can_hide_different_orders(monkeypatch):
    empty = trial(monkeypatch)
    old = trial(monkeypatch, previous=True)
    lost = trial(monkeypatch, "after_write")
    redirected = trial(monkeypatch, "view_failure")
    assert empty["client"] == lost["client"] == old["client"] == redirected["client"]
    assert empty["frontend"] == lost["frontend"] == old["frontend"] != redirected["frontend"]
    assert redirected["frontend"][2]["method"] == "GET"
    assert redirected["frontend"][2]["status"] == 500
    assert empty["order"] == {"item": None, "units": 0, "shipping_cents": 200, "charge_cents": 200}
    assert old["order"] == {"item": "earlier", "units": 1, "shipping_cents": 200, "charge_cents": 717}
    assert (
        lost["order"]
        == redirected["order"]
        == {"item": "requested", "units": 2, "shipping_cents": 200, "charge_cents": 1234}
    )
    for row in (empty, lost, old, redirected):
        assert all(word not in json.dumps(row) for word in ["private", "0PUK6V6EV0", "OLJCESPC7Z", "session"])


@pytest.mark.parametrize(
    "arm,previous,left",
    [
        ("before_write", False, 0),
        ("before_write", True, 1),
        ("view_failure", False, 2),
        ("after_write", False, 2),
    ],
)
def test_fail_closed_preserves_basket_and_reject_guard_only_checks_empty(monkeypatch, arm, previous, left):
    stopped = trial(monkeypatch, arm, stop=True, previous=previous)
    assert not stopped["submitted"] and stopped["order"] is None and stopped["remaining_units"] == left
    server = trial(monkeypatch, arm, reject=True, previous=previous)
    assert server["submitted"] and server["remaining_units"] == 0
    assert (server["order"] is None) == (not left)
    if left:
        assert server["order"]["units"] == left


def test_distinguishes_slow_redirect_and_standalone_task(monkeypatch):
    for kwargs in [{}, {"stop": True}, {"reject": True}]:
        for arm in ("normal", "view_wait"):
            row = trial(monkeypatch, arm, **kwargs)
            assert row["submitted"] and row["order"]["units"] == 2
            assert row["client"][-1]["ms"] == 4
            assert (row["client"][1]["ms"] > 200) == (arm == "view_wait")
    standalone = trial(monkeypatch, "view_failure", task="addToCart")
    assert standalone["order"] is None and standalone["remaining_units"] == 2


@pytest.mark.parametrize(
    "change",
    [
        lambda raw: raw[1][0].update({"http.req.id": "mismatch"}),
        lambda raw: raw[1].pop(0),
        lambda raw: raw[1].pop(),
        lambda raw: raw[1].insert(1, dict(raw[1][2])),
        lambda raw: raw[1][3].update({"quantity": 1}),
        lambda raw: raw[1][-1].update({"http.resp.status": 500}),
        lambda raw: raw[0]["requests"][1].update(error=False),
        lambda raw: raw[0]["requests"][1].update(ms=float("nan")),
        lambda raw: raw[0]["requests"].pop(),
        lambda raw: raw[2][0].update(session=6),
        lambda raw: raw[2][0].update(lines=False),
        lambda raw: raw[2][1].update(status="Unavailable"),
        lambda raw: raw[2].pop(2),
        lambda raw: raw[2].pop(-1),
        lambda raw: raw[2].pop(-3),
        lambda raw: raw[2][-3].update(product="OLJCESPC7Z"),
        lambda raw: raw[2][-2].update(nanos=1),
        lambda raw: raw[2].append(money("charge", 1234)),
        lambda raw: raw[2][-4].update(units=10),
    ],
)
def test_disagreement_fails_the_run(monkeypatch, change):
    raw = capture("after_write")
    change(raw)
    with pytest.raises(ValueError):
        trial(monkeypatch, "after_write", raw=raw)


def test_task_integrity_and_address_restrictions(tmp_path):
    with pytest.raises(ValueError, match="unexpected task layout"):
        journey_client.guarded(b"unexpected")
    with pytest.raises(ValueError):
        journey_client.run({"port": 80})
    with pytest.raises(ValueError):
        journey_client.run({"port": 12345, "session": "real", "task": "checkout"})
    with pytest.raises(ValueError):
        j._client(tmp_path, None, "http://example.net:12000", None, "checkout", False)
    with pytest.raises(ValueError):
        j.runtime.build(tmp_path, cart_trial=True, journey="reject_empty")
    with pytest.raises(ValueError):
        j.install(tmp_path, "unknown")
    source = tmp_path / "src/loadgenerator"
    source.mkdir(parents=True)
    (source / "locustfile.py").write_bytes(b"untrusted")
    with pytest.raises(ValueError):
        j._prepare(tmp_path, tmp_path)
    with pytest.raises(ValueError):
        journey_client._versions(b"wrong")


@pytest.mark.parametrize("enabled", [False, True])
def test_failed_task_disarms_control(monkeypatch, tmp_path, enabled):
    for name in ("front.log", "events.jsonl"):
        (tmp_path / name).touch()
    control = tmp_path / "probe.control"

    def fail(*_, trace, capture_headers):
        assert capture_headers
        assert trace is enabled
        assert control.read_text().startswith("Jview ")
        raise RuntimeError("failed")

    monkeypatch.setattr(j, "_client", fail)
    with pytest.raises(RuntimeError):
        j._request(tmp_path, None, "http://127.0.0.1:12000", "checkout", "Jview", trace=enabled)
    assert not control.exists()


@pytest.mark.parametrize("arm", j.FAILURES)
@pytest.mark.parametrize("start", j.STARTS)
def test_prior_items_and_failure_stage_are_independent(monkeypatch, arm, start):
    raw, front, rpc, remaining = capture(arm)
    rpc[0]["lines"] = int(any(start))
    cart = [start[0] + (0 if arm == "before_write" else 2), start[1]]
    until = next(i for i, e in enumerate(rpc) if e.get("kind") == "charge")
    assert rpc[until - 1]["method"] == "cartservice.GetCart"
    rpc[until - 1]["lines"] = sum(q > 0 for q in cart)
    rpc[until] = money("charge", 200 + sum(cart) * 517)
    lines = []
    for sku, n in reversed(list(zip(("0PUK6V6EV0", "OLJCESPC7Z"), cart))):
        if n:
            lines.extend([money("order_unit", 517), {"kind": "order_quantity", "product": sku, "quantity": n}])
    rpc[until + 3 : -2] = lines
    row = trial(monkeypatch, arm, raw=(raw, front, rpc, remaining), basket=start)
    assert row["before"] == list(start) and row["order"]["items"] == cart
    assert "previous" not in row and row["order"]["charge_cents"] == 200 + 517 * sum(cart)
    if lines:
        rpc[-3]["product"] = "not-captured"
        with pytest.raises(ValueError):
            trial(monkeypatch, arm, raw=(raw, front, rpc, remaining), basket=start)


def test_matrix_never_substitutes_order_line_count_for_quantity():
    item = {"kind": "order_quantity", "product": "0PUK6V6EV0", "quantity": 2}
    rpc = [
        money("charge", 2268),
        money("order_unit", 517),
        item,
        money("order_unit", 517),
        dict(item),
        money("order_shipping", 200),
    ]
    with pytest.raises(ValueError, match="duplicate"):
        j._receipt(rpc)
    assert len(j._cases("as_is", True)) == 9
    assert len(j._cases("as_is", False)) + len(j._cases("reject_empty", False)) == 19
    with pytest.raises(ValueError):
        j._trial(None, None, None, "reject_empty", "before_write", basket=(0, 0))
