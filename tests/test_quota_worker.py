"""Exercise the container script without network, subprocesses or real load."""

import json
import threading
from itertools import count
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from experiments.business import quota_worker as worker


class Clock:
    now = 0

    def monotonic_ns(self):
        return self.now

    def time_ns(self):
        # Deliberate wall clock regression must not change the schedule or RTT.
        return 1_700_000_000_000_000_000 - self.now

    def sleep(self, duration):
        self.now += round(duration * 1e9)


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(worker, "time", fake)
    return fake


def read_rows(capsys):
    lines = capsys.readouterr().out.splitlines()
    rows = [json.loads(line) for line in lines]
    assert [json.dumps(row, separators=(",", ":")) for row in rows] == lines
    assert [r["i"] for r in rows] == list(range(1, len(rows) + 1))
    return rows


def test_shipper_uses_process_cpu_and_start_relative_schedule(clock, capsys):
    clock.process_time_ns = count(0, 3_000_000).__next__
    worker.main("shipper")
    rows = read_rows(capsys)
    assert 300_000_000_000 < rows[-1]["mono"] < 320_000_000_000
    for i, row in enumerate(rows):
        assert set(row) == {"i", "at", "end", "mono", "cpu_us"}
        assert row["cpu_us"] == 12_000
        assert row["mono"] == i * 930_000_000
        assert row["at"] == row["end"] == 1_700_000_000_000 - i * 930


def test_schedule_does_not_drift_or_start_a_batch_after_deadline(clock, capsys):
    def batch(planned):
        lag = clock.now - planned
        clock.now += 1_080_000_000 if not planned else 1_000_000
        return {"lag": lag}

    worker.drive(batch, 1_860_000_001)
    rows = read_rows(capsys)
    assert [r["mono"] for r in rows] == [0, 1_080_000_000, 1_860_000_000]
    assert [r["lag"] for r in rows] == [0, 150_000_000, 0]
    assert all(r["end"] < r["at"] for r in rows)


@pytest.fixture
def transport():
    grpc = MagicMock()
    grpc.RpcError = TimeoutError
    grpc.server.return_value.add_insecure_port.return_value = 13550
    channel = grpc.insecure_channel.return_value.__enter__.return_value
    pb = Mock()
    for method in (pb.ListRecommendationsRequest, pb.ListProductsResponse, pb.Product):
        method.side_effect = SimpleNamespace
    return grpc, pb, channel.unary_unary.return_value


def test_one_warmup_one_channel_six_concurrent_calls_and_no_retries(
    transport, clock, capsys
):
    grpc, pb, call = transport
    ids = tuple(f"offer-{i}" for i in range(9))
    requests = count()
    durations = iter((2_000_000_000, 7_000_000))

    def advance():
        clock.now += next(durations)

    rendezvous = threading.Barrier(6, action=advance, timeout=5)

    def rpc(request, timeout):
        assert timeout == 2 and request.product_ids == [ids[0]]
        n = next(requests)
        if n:  # Only the warmup is single-flight.
            rendezvous.wait()
        if n == 1:
            raise TimeoutError
        catalog = grpc.unary_unary_rpc_method_handler.call_args.args[0]
        reply = catalog(None, None)
        assert tuple(p.id for p in reply.products) == ids
        selected = [ids[1]] * 5 if n == 2 else ids[1:6]
        return SimpleNamespace(product_ids=selected)

    call.side_effect = rpc
    worker.reader(grpc, pb, 2_000_000_001)
    first, second = read_rows(capsys)
    assert (first["ok"], first["catalog"]) == (4, 5)
    assert (second["ok"], second["catalog"]) == (6, 6)
    assert first["elapsed_us"] == [2_000_000] * 6
    assert second["elapsed_us"] == [7_000] * 6
    assert first["late_us"] == [0] * 6
    assert second["late_us"] == [1_070_000] * 6
    assert first["end"] == second["at"] < first["at"]
    assert call.call_count == 13
    grpc.insecure_channel.assert_called_once_with(
        "127.0.0.1:8080", options=(("grpc.enable_retries", 0),)
    )
    server = grpc.server.return_value
    server.add_insecure_port.assert_called_once_with("127.0.0.1:13550")
    server.stop.assert_called_once()
    service, methods = grpc.method_handlers_generic_handler.call_args.args
    assert service == "hipstershop.ProductCatalogService"
    assert set(methods) == {"ListProducts"}
    channel = grpc.insecure_channel.return_value.__enter__.return_value
    assert channel.unary_unary.call_args.args == (
        "/hipstershop.RecommendationService/ListRecommendations",
    )


@pytest.mark.parametrize("failure", ["port", "ready", "rpc", "invalid_return"])
def test_startup_failure_is_visible_and_emits_no_fake_batch(
    transport, clock, capsys, failure
):
    grpc, pb, call = transport
    server = grpc.server.return_value
    if failure == "port":
        server.add_insecure_port.return_value = 0
    elif failure == "ready":
        grpc.channel_ready_future.return_value.result.side_effect = TimeoutError
    elif failure == "rpc":
        call.side_effect = TimeoutError
    else:
        call.return_value = SimpleNamespace(product_ids=["offer-1"] * 5)
    with pytest.raises((RuntimeError, TimeoutError)):
        worker.reader(grpc, pb, 1)
    assert not capsys.readouterr().out
    assert call.call_count == int(failure in ("rpc", "invalid_return"))
    if failure != "port":
        server.stop.assert_called_once()


def test_unknown_role_fails_without_output(capsys):
    with pytest.raises(SystemExit):
        worker.main("server")
    assert not capsys.readouterr().out
