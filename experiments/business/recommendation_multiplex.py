"""Two overlapping recommendations using one real, local-only ListProducts channel."""

from __future__ import annotations

import argparse
import json
import random
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from queue import Queue

from . import recommendation_log, upstream
from . import recommendation_loopback as loop

MODES = ("ok", "near", "between", "late", "split", "one", "stack", "gray")
IP = "127.0.0.1"
HERE = Path(__file__).resolve().parent
SAMPLE = HERE / "recommendation_multiplex.jsonl"


def check(ok):
    if not ok:
        raise ValueError("unverified multiplexed RPC")


def schedule():
    rng = random.Random(2026122837)
    out = []

    def add(phase, mode, swap):
        out.append(
            {
                "id": f"p{len(out):02}",
                "phase": phase,
                "mode": mode,
                "swap": swap,
                "order": rng.sample([0, 1], 2),
            }
        )

    for phase, n in (("warm", 2), ("calibration", 4)):
        for i in range(n):
            add(phase, "ok", i % 2)
    for j in range(4):
        for mode in rng.sample(MODES, len(MODES)):
            add("trial", mode, j % 2)
    return out


def settings(mode):
    first = (168 if mode in ("split", "stack") else 8, 0)
    second = (8, 160 if mode == "split" else 0)
    late = [160 if mode in ("late", "one") else 0, 160 if mode == "late" else 0]
    near = 160 if mode == "near" else 0
    between = {"between": 160, "stack": 160, "gray": 65}.get(mode, 0)
    return (first, second), late, near, between


class Relay:
    """One connection, independent directions, ordered delivery by arrival deadline."""

    def __init__(self, port, observer=None):
        self.port = port
        self.observer = observer
        self.peers = []
        self.threads = []
        self.closing = threading.Event()
        self.error = None
        self.delay = 0

    def spawn(self, fn, *args):
        def work():
            try:
                fn(*args)
            except Exception as exc:  # noqa: BLE001 - propagate any worker failure to the collector
                if not self.closing.is_set():
                    self.error = exc
                    self.stop()

        t = threading.Thread(target=work, daemon=True)
        self.threads.append(t)
        t.start()

    def __enter__(self):
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind((IP, 0))
        self.listener.listen(1)
        self.local = self.listener.getsockname()[1]
        self.spawn(self.connect)
        return self

    def connect(self):
        src, _ = self.listener.accept()
        self.peers.append(src)
        self.listener.close()
        dst = socket.create_connection((IP, self.port), timeout=8)
        self.peers.append(dst)
        for sock in self.peers:
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for side, a, b in (("up", src, dst), ("down", dst, src)):
            q = Queue()
            self.spawn(self.read, a, side, q)
            self.spawn(self.write, b, q)

    def read(self, sock, side, q):
        try:
            while not self.closing.is_set():
                chunk = sock.recv(65536)
                at = loop._now()
                if not chunk:
                    raise ConnectionError("unexpected end of test channel")
                if self.observer is not None:
                    self.observer.feed(side, chunk, at)
                q.put((at, self.delay if side == "down" else 0, chunk))
        finally:
            q.put(None)

    def write(self, sock, q):
        while (next_item := q.get()) is not None:
            at, wait, data = next_item
            if wait:
                self.closing.wait(max(0, at + 1000 * wait - loop._now()) / 1e6)
            if self.closing.is_set():
                return
            sock.sendall(data)

    def verify(self):
        if self.error:
            raise RuntimeError("local relay failed") from self.error
        check(len(self.peers) == 2)

    def stop(self):
        self.closing.set()
        self.listener.close()
        for s in self.peers:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def __exit__(self, *exc):
        self.stop()
        for t in self.threads:
            if t != threading.current_thread():
                t.join(timeout=2)


class Pair(loop._Pair):
    def __init__(self, step):
        self.step = step
        plan, self.late, self.local, self.middle = settings(step["mode"])
        super().__init__(plan)
        self.checks = {}

    def catalog(self, proto, context):
        ticket = loop._meta(context, "trial")
        idx = list(self.tickets).index(ticket)
        result = super().catalog(proto, context)
        # Only the scorer sees this unused field's serialized length.
        result.products[0].description = "x" * (7 + (idx ^ self.step["swap"]))
        loop._wait(self.late[idx])
        with self.lock:
            self.checks[ticket] = (len(result.SerializeToString()), loop._now())
        return result

    def capture_pair(self, n, f):
        data = self.capture()
        check(set(n) == set(f) and len(n) == 2)
        receipts = {r.client: r for r in data.truth}
        server = {
            child: (ticket, left, right) for ticket, child, left, right in self.received
        }
        parents = {s.span: s for s in data.handlers}
        streams = {}
        for stream in n:
            a, b, size = n[stream]
            c, d, size_f = f[stream]
            check(size == size_f and a <= c <= d <= b and size not in streams)
            streams[size] = (stream, [a, b, c, d])
        check(abs(max(streams) - min(streams)) == 1)
        calls = []
        for s in data.clients:
            ticket, left, right = server[s.span]
            size, released = self.checks[ticket]
            stream, (a, b, c, d) = streams[size]
            handler = parents[s.parent]
            check(receipts[s.span].handler == s.parent)
            check(
                handler.start_us
                <= s.start_us
                <= a
                <= c
                <= left
                <= right
                <= released
                <= d
                <= b
                <= s.end_us
                <= handler.marker_us
                <= handler.end_us
            )
            calls.append(
                {
                    "client": [s.start_us, s.end_us, handler.marker_us],
                    "stream": stream,
                    "inside": [left, right, released],
                    "variant": list(self.tickets).index(ticket),
                }
            )
        check(len({c["stream"] for c in calls}) == 2)
        # The input order of the two tables must never itself be an identity key.
        flows = [{"stream": sid, "stamps": ts} for sid, ts in streams.values()]
        random.Random("streams" + self.step["id"]).shuffle(flows)
        random.Random("clients" + self.step["id"]).shuffle(calls)
        return {**self.step, "clients": calls, "flows": flows}


def run(source, target, *, audit=None):
    import google.protobuf
    import grpc

    from .recommendation_frames import Observer

    check((grpc.__version__, google.protobuf.__version__) == ("1.59.2", "4.25.0"))
    code = recommendation_log._load(source.resolve())
    proto = loop._protocol(source.resolve())
    pairs = [Pair(step) for step in schedule()]
    router = {ticket: p for p in pairs for ticket in p.tickets}
    check(len(router) == 2 * len(pairs))

    def catalog(req, context):
        return router[loop._meta(context, "trial")].catalog(proto, context)

    def recommend(req, context):
        return router[loop._meta(context, "trial")].recommend(
            code, proto, lookup, req, context
        )

    def send(ticket):
        result = call(
            proto.ListRecommendationsRequest(product_ids=loop._PRODUCTS[:1]),
            timeout=loop._TIMEOUT,
            metadata=(("trial", ticket),),
        )
        check(list(result.product_ids) == loop._PRODUCTS[1:6])

    with (
        target.open("x", encoding="utf8", newline="\n") as output,
        ExitStack() as stack,
    ):

        def store(row):
            output.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")
            output.flush()

        store(
            {
                "revision": upstream.REVISION,
                "grpc": grpc.__version__,
                "protobuf": google.protobuf.__version__,
            }
        )
        service, rpc = loop.CHILD.split("/")
        server = grpc.server(
            stack.enter_context(ThreadPoolExecutor(max_workers=3)),
            options=(("grpc.so_reuseport", 0),),
        )
        op = grpc.unary_unary_rpc_method_handler(
            catalog,
            request_deserializer=proto.Empty.FromString,
            response_serializer=proto.ListProductsResponse.SerializeToString,
        )
        server.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler(service, {rpc: op}),)
        )
        port = server.add_insecure_port(f"{IP}:0")
        check(port > 0)
        server.start()
        stack.callback(lambda: server.stop(0).wait(timeout=loop._TIMEOUT))
        n, f = Observer(), Observer()
        far = stack.enter_context(Relay(port, f))
        middle = stack.enter_context(
            Relay(far.local) if audit is None else audit.relay(far.local, "middle")
        )
        near = stack.enter_context(Relay(middle.local, n))
        local = stack.enter_context(
            Relay(near.local) if audit is None else audit.relay(near.local, "local")
        )
        hops = (local, near, middle, far)
        channel = stack.enter_context(
            grpc.insecure_channel(f"{IP}:{local.local}", options=loop._OPTIONS)
        )
        lookup = channel.unary_unary(
            "/" + loop.CHILD,
            request_serializer=proto.Empty.SerializeToString,
            response_deserializer=proto.ListProductsResponse.FromString,
        )
        call = stack.enter_context(
            loop._service(
                grpc,
                loop.PARENT,
                recommend,
                proto.ListRecommendationsRequest,
                proto.ListRecommendationsResponse,
            )
        )
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=2))
        for pair in pairs:
            try:
                if audit is None:
                    local.delay = pair.local
                    middle.delay = pair.middle
                else:
                    audit.begin(pair)
                keys = list(pair.tickets)
                jobs = [pool.submit(send, keys[j]) for j in pair.step["order"]]
                for job in jobs:
                    job.result(timeout=loop._TIMEOUT + 1)
                for h in hops:
                    h.verify()
                row = pair.capture_pair(n.read(), f.read())
                if pair.step["phase"] == "calibration":
                    check(
                        all(
                            r["client"][1] - r["client"][0] <= 40_000
                            for r in row["clients"]
                        )
                    )
                if audit is not None:
                    audit.finish(pair)
                store(row)
            except Exception:
                store({"failure": pair.step["id"]})
                for h in hops:
                    if h.error:
                        raise RuntimeError("observation interrupted") from h.error
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    run(args.source, args.target)


if __name__ == "__main__":
    main()
