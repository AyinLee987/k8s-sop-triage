"""Run the exact R295 sidecar script with in-memory calls and a synthetic clock."""

import hashlib
import json
import sys
import time
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from experiments.business import checkout_probe_client as client
from experiments.business import mail_phase_fixture as fixture

CART = "hipstershop.CartService"
MAIL = "hipstershop.EmailService"
SEND = "SendOrderConfirmation"
ARMS = {"N", "C", "E", "R", "CE", "CR"}


def test_schedule():
    arms = fixture.schedule()
    assert arms == fixture.schedule()
    assert len(arms) == 80
    for stage in range(4):
        for seq in (0, 1):
            assert arms[client.user(stage, seq)] == "N"
        if stage:
            for side in "AB":
                sequence = [
                    arms[client.user(stage, i)]
                    for i in range(2, 26)
                    if client.direction(stage, i) == side
                ]
                assert set(sequence[:6]) == set(sequence[6:]) == ARMS
    assert [arms[client.user(1, i)] for i in range(2, 14, 2)] == [
        "N",
        "C",
        "CE",
        "CR",
        "R",
        "E",
    ]


@pytest.mark.parametrize("bad", [None, True, "", "a", "AB", "A\n", "B'", 1])
def test_only_fixed_sides(bad):
    with pytest.raises(ValueError):
        fixture.render(bad)


class Aborted(Exception):
    pass


def run(monkeypatch, side, exercise, *, fail_port=0):
    now = 0
    listeners, channels, calls, output = {}, [], [], []

    def sleep(seconds):
        nonlocal now
        assert seconds > 0
        # Overshoot every requested sleep to distinguish measurements from labels.
        now += round(seconds * 1e9) + 71

    class Channel:
        def __init__(self, target, options):
            assert dict(options) == {
                "grpc.enable_retries": 0,
                "grpc.enable_http_proxy": 0,
            }
            self.target = target

        def __enter__(self):
            channels.append(self.target)
            return self

        def __exit__(self, *_):
            channels.remove(self.target)

        def result(self, timeout):
            nonlocal now
            assert 0 < timeout <= 120
            now += 1_000_000_000

        def unary_unary(self, path):
            def call(raw, timeout, wait_for_ready):
                nonlocal now
                assert timeout == 5 and wait_for_ready is False
                calls.append((self.target, path, raw, now))
                now += 1453
                if getattr(raw, "fail", False):
                    raise RuntimeError("private payload")
                return b"private reply"

            return call

    class Server:
        def __init__(self, pool, options):
            assert dict(options) == {"grpc.so_reuseport": 0}

        def add_generic_rpc_handlers(self, handlers):
            (self.handler,) = handlers

        def add_insecure_port(self, address):
            host, port = address.split(":")
            assert host == "127.0.0.1"
            self.port = int(port)
            return 0 if self.port == fail_port else self.port

        def start(self):
            assert self.port not in listeners
            listeners[self.port] = self.handler

        def stop(self, grace):
            assert grace is None
            listeners.pop(self.port)

        def wait_for_termination(self, timeout):
            assert timeout == 25 * 60 - 2
            assert channels == ["cartservice:7070", "emailservice:5000"]
            assert set(listeners) == {17070, 15000}
            cart, cart_methods = listeners[17070]
            mail, mail_methods = listeners[15000]
            assert cart == CART and set(cart_methods) == {"GetCart", "EmptyCart"}
            assert mail == MAIL and set(mail_methods) == {SEND}
            assert output == ["READY"]
            exercise({**cart_methods, **mail_methods}, calls, output, lambda: now)

    def decode(raw):
        if isinstance(raw, bytes):
            raise TypeError("private malformed payload")
        return raw

    def emit(line, flush):
        assert flush
        output.append(line)

    grpc = SimpleNamespace(
        insecure_channel=Channel,
        channel_ready_future=lambda channel: channel,
        unary_unary_rpc_method_handler=lambda fn: fn,
        method_handlers_generic_handler=lambda service, table: (service, table),
        server=Server,
        StatusCode=SimpleNamespace(UNAVAILABLE="unavailable"),
    )
    message = SimpleNamespace(FromString=decode)
    pb = SimpleNamespace(
        GetCartRequest=message,
        EmptyCartRequest=message,
        SendOrderConfirmationRequest=message,
    )
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "grpc", grpc)
        patch.setitem(sys.modules, "demo_pb2", pb)
        patch.setattr(time, "sleep", sleep)
        patch.setattr(time, "monotonic_ns", lambda: now)
        script = compile(fixture.render(side), "<mail-phase>", "exec")
        with pytest.raises(SystemExit, match="1") if fail_port else nullcontext():
            exec(script, {"print": emit})  # noqa: S102 - only the local fixed fixture
        if fail_port:
            assert output == ["ERROR"]
    assert not listeners and not channels
    assert not any("private" in line or "@" in line for line in output)
    return calls, output


def abort(code, detail):
    assert code == "unavailable" and detail == "test call failed"
    raise Aborted


CONTEXT = SimpleNamespace(abort=abort, is_active=lambda: True)


def confirmation(key, order="private order"):
    return SimpleNamespace(
        email=key + "@example.invalid", order=SimpleNamespace(order_id=order)
    )


@pytest.mark.parametrize("side", ["A", "B"])
def test_all_phases_both_routes(monkeypatch, side):
    arms = fixture.schedule()

    def exercise(handlers, calls, output, now):
        for stage in range(4):
            for seq in range(26 if stage else 2):
                if client.direction(stage, seq) != side:
                    continue
                key = client.user(stage, seq)
                arm = arms[key]
                order = f"private order {key}"
                for method in ("GetCart", "EmptyCart", SEND):
                    mail = method == SEND
                    req = (
                        confirmation(key, order)
                        if mail
                        else SimpleNamespace(user_id=key)
                    )
                    start = now()
                    assert handlers[method](req, CONTEXT) == b"private reply"
                    target, path, raw, sent = calls[-1]
                    assert target == (
                        "emailservice:5000" if mail else "cartservice:7070"
                    )
                    assert path == f"/{MAIL if mail else CART}/{method}" and raw is req
                    ms = (93 if mail else 92) if len(arm) == 2 else 185
                    slept = ms * 1_000_000 + 71
                    before = (method == "EmptyCart" and "C" in arm) or (
                        mail and "E" in arm
                    )
                    pre = slept if before else 0
                    post = slept if mail and "R" in arm else 0
                    assert sent - start == pre and now() - sent == 1453 + post
                    digest = hashlib.sha256(order.encode()).hexdigest() if mail else ""
                    assert json.loads(output[-1]) == [
                        key,
                        method,
                        pre + 1453 + post,
                        pre,
                        post,
                        digest,
                    ]

    calls, output = run(monkeypatch, side, exercise)
    assert len(calls) == 120 and len(output) == 121


def test_unbound_duplicate_cancelled_and_failed_calls_are_visible(monkeypatch):
    def exercise(handlers, calls, output, now):
        key, opposite = client.user(1, 2), client.user(1, 3)
        assert client.direction(1, 2) == "A"
        bad_mail = confirmation(key)
        bad_mail.email += ".private"
        for method, req in [
            ("GetCart", SimpleNamespace(user_id=opposite)),
            ("EmptyCart", SimpleNamespace(user_id=client.user(4, 2))),
            ("GetCart", SimpleNamespace(user_id="private user")),
            (SEND, confirmation(opposite)),
            (SEND, confirmation(key, "  ")),
            (SEND, bad_mail),
            (SEND, b"broken"),
        ]:
            with pytest.raises(Aborted):
                handlers[method](req, CONTEXT)
        assert not calls and output == ["READY"] + ["ERROR"] * 7
        req = SimpleNamespace(user_id=key)
        handlers["GetCart"](req, CONTEXT)
        with pytest.raises(Aborted):
            handlers["GetCart"](req, CONTEXT)
        assert len(calls) == 1
        with pytest.raises(Aborted):
            handlers["EmptyCart"](SimpleNamespace(user_id=key, fail=True), CONTEXT)
        with pytest.raises(Aborted):
            handlers[SEND](
                confirmation(key), SimpleNamespace(abort=abort, is_active=lambda: False)
            )
        assert len(calls) == 3 and output[-3:] == ["ERROR"] * 3
        with pytest.raises(Aborted):
            handlers[SEND](confirmation(client.user(1, 4)), CONTEXT)
        assert len(calls) == 3 and output[-4:] == ["ERROR"] * 4

    run(monkeypatch, "A", exercise)


@pytest.mark.parametrize("port", [17070, 15000])
def test_startup_failure_no_ready(monkeypatch, port):
    run(monkeypatch, "B", None, fail_port=port)
