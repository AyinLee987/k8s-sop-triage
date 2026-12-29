"""Offline tests for the exact worker using a synthetic clock and in-memory RPCs."""

import inspect
import json
import sys
import time
from datetime import date
from types import SimpleNamespace

import pytest

from experiments.business import checkout_probe_client as client

NS = "sop-copy-01234567abcd"
IPS = ("10.244.0.17", "10.244.0.18", "10.244.0.19")
WALL_ORIGIN = 1_800_000_000_000_000_000


@pytest.mark.parametrize("stage", range(14))
def test_restricted_template(stage):
    pod = client.pod(NS, stage, IPS)
    assert pod["metadata"] == {
        "name": f"checkout-check-{stage}",
        "namespace": NS,
        "labels": {"study": "sop-copy", "instance": NS, "app": "checkout-check"},
    }
    command = pod["spec"]["containers"][0]["command"]
    expected = client.catalog.pod(NS, 1, IPS[:2])
    expected["spec"]["containers"][0]["command"][-1] = command[-1]
    assert pod["spec"] == expected["spec"]
    script = "\n".join(
        inspect.getsource(fn)
        for fn in (client._check, client.user, client.direction, client._worker)
    )
    assert command[-1] == script + f"\n_worker({IPS!r}, {stage}, 2600000000)\n"
    compile(command[-1], "<lab-check>", "exec")


def test_clocked_is_opt_in():
    default = client.pod(NS, 1, IPS)
    assert default == client.pod(NS, 1, IPS, clocked=False)
    command = client.pod(NS, 1, IPS, clocked=True)["spec"]["containers"][0]["command"]
    assert command[-1].endswith(f"\n_worker({IPS!r}, 1, 2600000000, clocked=True)\n")
    compile(command[-1], "<clocked-lab-check>", "exec")
    with pytest.raises(ValueError):
        client.pod(NS, 1, IPS, clocked=1)


@pytest.mark.parametrize(
    "params",
    [
        ("boutique", 1, IPS),
        (NS, -1, IPS),
        (NS, 14, IPS),
        (NS, True, IPS),
        (NS, 1, list(IPS)),
        (NS, 1, IPS[:2]),
        (NS, 1, (IPS[0], IPS[1], IPS[0])),
        (NS, 1, (IPS[0], IPS[0], IPS[2])),
        (NS, 1, ("127.0.0.1", *IPS[1:])),
        (NS, 1, (IPS[0], "example.com", IPS[2])),
        (NS, 1, (*IPS[:2], "10.244.0.255")),
        (NS, 1, (*IPS[:2], "10.244.0.1")),
        (NS, 1, (*IPS[:2], "10.244.1.2")),
    ],
)
def test_unsafe_inputs(params):
    with pytest.raises(ValueError):
        client.pod(*params)


def test_visit_identity_and_order():
    users = set()
    for stage in range(14):
        n = 26 if stage else 2
        sides = "".join(client.direction(stage, i) for i in range(n))
        assert sides == ("AB" if stage % 2 else "BA") * (n // 2)
        users.update(client.user(stage, i) for i in range(n))
        for fn in (client.user, client.direction):
            for invalid in (True, -1, n, 1.0):
                with pytest.raises(ValueError):
                    fn(stage, invalid)
    assert len(users) == 13 * 26 + 2


def run(monkeypatch, stage=1, issue=None, *, clocked=False):
    clock = 0
    replies = []
    added = []
    placed = []
    closed = []
    target = {
        f"ipv4:{ip}:{port}": name
        for ip, port, name in zip(
            IPS, (7070, 5050, 5050), ("cart", "A", "B"), strict=True
        )
    }

    def advance(ns):
        nonlocal clock
        clock += ns

    def wall():
        assert clocked
        before = len(added) > len(placed)
        if len(added) == 5 and issue == ("before_clock" if before else "after_clock"):
            raise OSError("private clock failure")
        offset = WALL_ORIGIN
        if issue == "backwards" and not before:
            offset -= 1_000_000_000
        value = offset + clock + (3 if before else 5)
        advance(11 if before else 23)
        return value

    def sleep(seconds):
        assert seconds > 0
        advance(round(seconds * 1e9))
        if issue == "late" and len(added) == 3:
            advance(100_000_001)

    class Message(SimpleNamespace):
        def SerializeToString(self):
            return self

    class Channel:
        def __init__(self, address, options):
            self.side = target[address]
            assert dict(options) == {
                "grpc.enable_retries": 0,
                "grpc.enable_http_proxy": 0,
            }

        def __enter__(self):
            return self

        def __exit__(self, *_):
            closed.append(self.side)

        def result(self, timeout):
            assert timeout == 8
            advance(13_000_000)
            if self.side == "A" and issue == "connect":
                raise TimeoutError("private endpoint")

        def unary_unary(self, path):
            if self.side == "cart":
                assert path == "/hipstershop.CartService/AddItem"
                return self.add
            assert path == "/hipstershop.CheckoutService/PlaceOrder"
            return self.place

        def add(self, req, timeout, wait_for_ready):
            assert timeout == 5 and wait_for_ready is False
            seq = len(added)
            assert seq == len(placed)
            assert req.user_id == client.user(stage, seq)
            assert req.item.quantity == 1 and req.item.product_id == "OLJCESPC7Z"
            added.append(clock)
            advance(205_000_000)
            if issue == "add" and seq == 4:
                raise RuntimeError("private cart")
            return b""

        def place(self, req, timeout, wait_for_ready):
            assert timeout == 6 and wait_for_ready is False
            seq = len(placed)
            assert self.side == client.direction(stage, seq)
            assert req.user_id == client.user(stage, seq)
            assert (
                req.email == req.user_id + "@example.invalid"
                and req.user_currency == "USD"
            )
            assert req.credit_card.credit_card_expiration_year > date.today().year
            assert 1 <= req.credit_card.credit_card_expiration_month <= 12
            assert req.credit_card.credit_card_number.startswith("4")
            placed.append(clock)
            advance(33_000_000 if self.side == "A" else 222_000_000)
            item = Message(product_id="OLJCESPC7Z", quantity=1)
            order = Message(order_id=f"sensitive-{seq}", items=[Message(item=item)])
            if seq == 4:
                if issue == "rpc":
                    raise RuntimeError("private response")
                if issue == "duplicate":
                    order.order_id = "sensitive-1"
                if issue == "empty":
                    order.order_id = ""
                if issue == "wrong":
                    item.product_id = "other"
                if issue == "quantity":
                    item.quantity = 2
                if issue == "extra":
                    order.items *= 2
            return Message(order=order)

    pb = SimpleNamespace(
        Address=Message,
        CreditCardInfo=Message,
        CartItem=Message,
        AddItemRequest=Message,
        PlaceOrderRequest=Message,
        PlaceOrderResponse=SimpleNamespace(FromString=lambda r: r),
    )
    grpc = SimpleNamespace(
        insecure_channel=Channel,
        RpcError=RuntimeError,
        channel_ready_future=lambda ch: ch,
        FutureTimeoutError=TimeoutError,
    )
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "demo_pb2", pb)
        patch.setitem(sys.modules, "grpc", grpc)
        patch.setitem(
            sys.modules,
            "google.protobuf.message",
            SimpleNamespace(DecodeError=ValueError),
        )
        patch.setattr(time, "sleep", sleep)
        patch.setattr(time, "monotonic_ns", lambda: clock)
        patch.setattr(time, "time_ns", wall)
        patch.setattr(
            client, "print", lambda line, flush: replies.append(line), raising=False
        )
        client._worker(IPS, stage, client.PERIOD_NS, clocked=clocked)
    (line,) = replies
    assert len(line.splitlines()) == 1
    assert not any(
        raw in line
        for raw in (
            *IPS,
            "lab-check",
            "sensitive",
            "private",
            "OLJCESPC7Z",
            "@",
            "4432",
            "Demo",
        )
    )
    assert closed == (["A", "cart"] if issue == "connect" else ["B", "A", "cart"])
    data = json.loads(line)
    payload = json.dumps(data["payload"]) if clocked else line
    parsed = client.parse("2026-12-30T12:34:56.789123456Z " + payload)
    assert json.loads(json.dumps(parsed, allow_nan=False)) == parsed
    return parsed, added, placed, data


@pytest.mark.parametrize("stage", [0, 1, 2, 13])
@pytest.mark.parametrize("issue", [None, "backwards"])
def test_clock_brackets_and_unchanged_payload(monkeypatch, stage, issue):
    *_, baseline = run(monkeypatch, stage)
    result, added, placed, data = run(monkeypatch, stage, issue, clocked=True)
    assert data.keys() == {"payload", "clocks"}
    assert data["payload"] == baseline and result["valid"]
    assert len(data["clocks"]) == len(placed) == (26 if stage else 2)
    for i, (left, w0, m1, m2, w1, right) in enumerate(data["clocks"]):
        assert (left, right) == (11, 23)
        assert m1 == placed[i] == added[i] + 205_000_000 + left
        assert m2 - m1 == baseline[2][i][4]
        assert w0 == WALL_ORIGIN + m1 - left + 3
        assert w1 == WALL_ORIGIN + m2 + 5 - (1_000_000_000 if issue else 0)


@pytest.mark.parametrize(
    "issue,adds,calls,clocks",
    [
        ("connect", 0, 0, 0),
        ("add", 5, 4, 4),
        ("before_clock", 5, 4, 4),
        ("after_clock", 5, 5, 4),
        ("rpc", 5, 5, 5),
        ("duplicate", 5, 5, 5),
    ],
)
def test_clocked_failure_no_more_orders(monkeypatch, issue, adds, calls, clocks):
    result, added, placed, data = run(monkeypatch, issue=issue, clocked=True)
    assert not result["valid"]
    assert (len(added), len(placed), len(data["clocks"])) == (adds, calls, clocks)
    for i, (_, _, m1, m2, _, _) in enumerate(data["clocks"]):
        assert m1 == placed[i] and m2 - m1 == data["payload"][2][i][4]


@pytest.mark.parametrize("stage", [0, 1, 2, 13])
def test_serial_schedule(monkeypatch, stage):
    result, added, placed, _ = run(monkeypatch, stage)
    assert result["valid"] and result["stage"] == stage
    assert result["attempts"] == (24 if stage else 2)
    assert result["missed"] == result["failed"] == result["late"] == 0
    assert result["ready_ms"] == {"cart": 13, "A": 13, "B": 13}
    assert len(result["warmup"]) == 2 and len(result["rows"]) == (24 if stage else 0)
    if stage:
        assert added[2:] == [added[2] + i * 2_600_000_000 for i in range(24)]
    for i, row in enumerate(result["warmup"] + result["rows"]):
        assert placed[i] == added[i] + 205_000_000
        assert row == {
            "seq": i,
            "side": client.direction(stage, i),
            "late_ms": 0,
            "add_ms": 205,
            "elapsed_ms": 33 if row["side"] == "A" else 222,
            "ok": True,
        }


@pytest.mark.parametrize(
    "issue",
    [
        "connect",
        "add",
        "rpc",
        "duplicate",
        "empty",
        "wrong",
        "quantity",
        "extra",
        "late",
    ],
)
def test_invalid_window_stops_on_failure(monkeypatch, issue):
    result, added, placed, _ = run(monkeypatch, issue=issue)
    assert not result["valid"]
    if issue == "connect":
        assert not added and not placed and result["ready_ms"]["A"] is None
    elif issue == "late":
        assert result["late"] == 1 and result["max_late_ms"] == 100.000001
        assert result["rows"][2]["late_ms"] == 0
    else:
        assert len(added) == 5 and len(placed) == (4 if issue == "add" else 5)
        assert result["failed"] == 1 and result["missed"] == 21
        assert result["rows"][-1]["elapsed_ms"] == (None if issue == "add" else 33)


def test_timing_threshold_partial_and_order(monkeypatch):
    *_, data = run(monkeypatch)
    data[-1][2][2] = 100_000_000
    assert client.parse(json.dumps(data))["valid"]
    data[-1].pop()
    assert not client.parse(json.dumps(data))["valid"]
    data[-1][1][-1] = False
    assert not client.parse(json.dumps(data))["valid"]
    data[-1][2][3] = 2_600_000_000
    with pytest.raises(ValueError):
        client.parse(json.dumps(data))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "private",
        "{}",
        "[14,[],[]]",
        '[1,[0,0,0],[[1,"B",0,1,1,true]]]',
        '[1,[1,2,3],[[0,"B",0,1,1,true]]]',
        '[1,[1,2,3],[[0,"A",0,1,null,true]]]',
        '[1,[1,2,3],[[0,"A",0,1,1,true,"private"]]]',
        '[1,[1,2,3],[[0,"A",0,1,-1,true]]]',
        '[1,[1,2,3],[[0,"A",0,1,1,1]]]',
    ],
)
def test_reject_bad_record(text):
    with pytest.raises(ValueError) as exc:
        client.parse(text)
    assert "private" not in str(exc.value)
