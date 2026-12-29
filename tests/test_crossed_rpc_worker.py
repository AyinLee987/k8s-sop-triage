"""Offline execution of the exact standalone gRPC payload through in-memory callbacks."""

import builtins
import inspect
import json
from itertools import count
from types import CodeType, FunctionType, SimpleNamespace

import pytest

from experiments.business import crossed_rpc_worker as worker

IPS = ("10.244.0.5", "10.244.0.6")
START = 1_000_000_000
SOURCE = inspect.getsource(worker.run)
(PAYLOAD,) = (
    code
    for code in compile(SOURCE, "<worker>", "exec").co_consts
    if isinstance(code, CodeType) and code.co_name == "run"
)


class RpcError(Exception):
    pass


class Shutdown(Exception):
    pass


def money(**kw):
    return SimpleNamespace(**kw)


def conversion(**kw):
    assert set(kw) == {"from", "to_code"}
    assert vars(kw["from"]) == {"currency_code": "USD", "units": 10}
    assert kw["to_code"] == "EUR"
    return SimpleNamespace(SerializeToString=lambda: b"usd10")


def catalog(data):
    ids = ["OLJCESPC7Z", *map(str, range(8))]
    if data != b"ok":
        ids[-1] = ids[1]
    return SimpleNamespace(products=[SimpleNamespace(id=x) for x in ids])


class Harness:
    def __init__(self, path):
        self.path = path
        self.headers = []
        self.rows = []
        self.sleeps = []
        self.handlers = {}
        self.addresses = []
        self.fail = {}
        self.clock = 0
        self.counter = count()
        self.bound = []
        self.backend_calls = []
        self.closed = []
        self.bindings = {
            "currency": ("hipstershop.CurrencyService", "Convert", 7000, b"usd10"),
            "catalog": ("hipstershop.ProductCatalogService", "ListProducts", 3550, b""),
        }

    def readlink(self, path):
        assert path == "/proc/self/ns/time"
        return "time:[123]"

    def now(self):
        return self.clock + next(self.counter)

    def sleep(self, t):
        self.sleeps.append(t)
        if t == 1 and self.sleeps.count(1) > 1:
            raise Shutdown
        self.clock += round(t * 1e9)

    def log(self, body, *, flush):
        assert flush and "\n" not in body
        self.rows.append(json.loads(body))

    def connect(self, address, *, options):
        assert dict(options) == {"grpc.enable_retries": 0, "grpc.enable_http_proxy": 0}
        self.addresses.append(address)
        name, method, port, request = self.bindings[self.path]

        def unary(route, request_serializer=None, response_deserializer=None):
            assert route == f"/{name}/{method}"

            def invoke(body, *, metadata, timeout, wait_for_ready):
                ((key, ident),) = metadata
                assert (
                    key == "x-lab-attempt"
                    and body == request
                    and wait_for_ready is False
                )
                if address == f"ipv4:127.0.0.1:{port}":
                    assert (
                        request_serializer is response_deserializer is None
                        and timeout == 3
                    )
                    self.backend_calls.append(ident)
                    result = self.fail.get(ident, b"ok")
                    if result == "rpc":
                        raise RpcError()
                    return result
                assert (
                    address == f"ipv4:{IPS['XY'.index(ident[1])]}:17070"
                    and timeout == 4
                )
                self.headers.append(ident)
                return response_deserializer(
                    self.forward(ident[1], metadata, request_serializer(body))
                )

            return invoke

        return SimpleNamespace(
            unary_unary=unary, close=lambda: self.closed.append(address)
        )

    def forward(self, role, metadata, body):
        def abort(status, message):
            raise RpcError(status)

        context = SimpleNamespace(invocation_metadata=lambda: metadata, abort=abort)
        handle, read, write = self.handlers[role]
        return write(handle(read(body), context))

    def server(self, pool, *, options):
        assert dict(options) == {"grpc.max_receive_message_length": 256}

        def register(services):
            ((name, methods),) = services
            (method,) = methods
            assert (name, method) == self.bindings[self.path][:2]
            self.handlers[self.rows[-1][1]] = methods[method]

        def bind(address):
            assert address == "0.0.0.0:17070"
            self.bound.append(address)
            return 17070

        return SimpleNamespace(
            add_generic_rpc_handlers=register,
            add_insecure_port=bind,
            start=lambda: None,
            stop=lambda _: None,
        )

    def launch(self, *args):
        def get_channel_ready(channel):
            def ready(timeout):
                assert timeout == (20 if args[0] in ("A", "B") else 120)

            return SimpleNamespace(result=ready)

        grpc = SimpleNamespace(
            insecure_channel=self.connect,
            channel_ready_future=get_channel_ready,
            server=self.server,
            RpcError=RpcError,
            StatusCode=SimpleNamespace(
                INVALID_ARGUMENT="invalid", UNAVAILABLE="unavailable"
            ),
            unary_unary_rpc_method_handler=lambda fn, request_deserializer, response_serializer: (
                fn,
                request_deserializer,
                response_serializer,
            ),
            method_handlers_generic_handler=lambda name, methods: (name, methods),
        )
        money.FromString = lambda data: money(
            currency_code="EUR" if data == b"ok" else "USD", units=9, nanos=200
        )
        imports = {
            "os": SimpleNamespace(readlink=self.readlink),
            "time": SimpleNamespace(monotonic_ns=self.now, sleep=self.sleep),
            "grpc": grpc,
            "demo_pb2": SimpleNamespace(
                Money=money,
                CurrencyConversionRequest=conversion,
                ListProductsResponse=SimpleNamespace(FromString=catalog),
            ),
            "google.protobuf.message": SimpleNamespace(DecodeError=ValueError),
        }

        def resolve(name, *a, **kw):
            if name in imports:
                return imports[name]
            return builtins.__import__(name, *a, **kw)

        ns = {
            "__builtins__": {**vars(builtins), "__import__": resolve, "print": self.log}
        }
        FunctionType(PAYLOAD, ns)(*args)

    def serve(self, k, pause=0, n=3):
        self.sleeps.clear()
        with pytest.raises(Shutdown):
            self.launch(k, self.path, (), 0, pause, n)
        assert self.rows[-3][0:3] == ["clock", k, "time:[123]"]
        assert self.rows[-2][:2] == ["ready", k] and self.rows[-1][:2] == ["tick", k]
        self.sleeps.clear()
        self.clock = 0


@pytest.mark.parametrize("path,pause,n", [("currency", 157, 3), ("catalog", 181, 24)])
def test_matched_calls_and_simultaneous_batches(path, pause, n):
    case = Harness(path)
    case.serve("X", pause, n)
    case.serve("Y", 0, n)
    for role in "AB":
        case.clock = 0
        case.launch(role, path, IPS, START, 0, n)

    expected = {
        f"{edge}-{batch:02d}-{slot:02d}-1"
        for edge in ("AX", "AY", "BX", "BY")
        for batch in range(n + 1)
        for slot in range(1, 9 if batch else 2)
    }
    assert sorted(expected) == sorted(case.backend_calls) == sorted(case.headers)
    assert case.sleeps.count(pause / 1000) == 2 * n * 8
    assert case.sleeps.count(90) == 2
    assert (
        len(case.bound) == 2
        and len(case.addresses) == 6
        and sorted(case.addresses) == sorted(case.closed)
    )
    assert [(r[0], r[1]) for r in case.rows if r[0] in ("ready", "done")] == [
        ("ready", "X"),
        ("ready", "Y"),
        ("ready", "A"),
        ("done", "A"),
        ("ready", "B"),
        ("done", "B"),
    ]
    clients = {row[1]: row for row in case.rows if row[0] == "client"}
    servers = {row[1]: row for row in case.rows if row[0] == "server"}
    assert len(case.rows) == 12 + 2 * len(expected)
    assert clients.keys() == servers.keys() == expected
    for ident in expected:
        row = clients[ident]
        _, _, due, started, sent, read, end, ok = row
        target, _, received, handler, before, after, finished, reply, served = servers[
            ident
        ]
        assert target == "server" and served is True and ok is True
        batch = int(ident[3:5])
        assert due == (START + (batch - 1) * 2_300_000_000 if batch else 0)
        assert (
            due
            <= started
            <= sent
            <= received
            <= handler
            <= before
            <= after
            <= finished
            <= reply
            <= read
            <= end
        )
        if batch and ident[1] == "X":
            assert before - handler >= pause * 1_000_000


@pytest.mark.parametrize("path", ["currency", "catalog"])
def test_rpc_failure_and_bad_payload_are_preserved(path):
    case = Harness(path)
    case.serve("X")
    case.serve("Y")
    case.fail = {"AX-01-08-1": "rpc", "AY-02-01-1": b"invalid"}
    case.launch("A", path, IPS, START, 0, 3)
    for kind in ("server", "client"):
        found = [row for row in case.rows if row[0] == kind]
        assert len(found) == 50
        assert {row[1] for row in found if not row[-1]} == case.fail.keys()
    assert case.rows[-1][:2] == ["done", "A"]


@pytest.mark.parametrize(
    "ident",
    ["other", "AX-04-01-1", "AY-01-01-1", "AX-00-02-1", "AX-03-09-1", "AX-01-01-2"],
)
def test_bad_attempt_never_forwarded(ident):
    case = Harness("catalog")
    case.serve("X")
    with pytest.raises(RpcError):
        case.forward("X", (("x-lab-attempt", ident),), b"")
    assert not case.backend_calls


def test_missing_clock_and_rejected_warmup_do_not_claim_client_readiness():
    def missing(path):
        raise OSError

    case = Harness("catalog")
    case.serve("X")
    case.serve("Y")
    case.readlink = missing
    case.fail = {"AX-00-01-1": "rpc"}
    case.launch("A", "catalog", IPS, START, 0, 3)
    assert any(row[:3] == ["clock", "A", "unknown"] for row in case.rows)
    assert sorted(case.headers) == ["AX-00-01-1", "AY-00-01-1"]
    assert all(row[:2] not in (["ready", "A"], ["done", "A"]) for row in case.rows)


def test_bad_payload_and_duplicate_attempt():
    case = Harness("currency")
    case.serve("X")
    ident = "BX-01-02-1"
    meta = (("x-lab-attempt", ident),)
    with pytest.raises(RpcError):
        case.forward("X", meta * 2, b"usd10")
    assert case.forward("X", meta, b"usd10") == b"ok"
    with pytest.raises(RpcError):
        case.forward("X", meta, b"usd10")
    with pytest.raises(RpcError):
        case.forward("X", (("x-lab-attempt", "BX-01-03-1"),), b"other")
    assert case.backend_calls == [ident]
    assert [r[-1] for r in case.rows if r[0] == "server"] == [True, False, False]


@pytest.mark.parametrize(
    "args",
    [
        ("A", "currency", ("127.0.0.1", IPS[0]), START, 0, 3),
        ("B", "catalog", IPS[:1] * 2, START, 0, 3),
        ("X", "currency", IPS, 0, 0, 3),
        ("B", "catalog", IPS, START, 181, 3),
        ("A", "catalog", IPS, 0, 0, 3),
        ("Y", "catalog", (), 0, 157, 3),
        ("Z", "catalog", (), 0, 0, 3),
        ("Y", "other", (), 0, 0, 3),
        ("A", "catalog", IPS, START, 0, 30),
    ],
)
def test_bad_config(args):
    case = Harness("catalog")
    with pytest.raises(ValueError):
        case.launch(*args)
    assert not case.addresses and not case.bound
