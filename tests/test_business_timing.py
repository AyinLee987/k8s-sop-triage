"""These checks need neither the Go source tree nor external dependencies."""

from __future__ import annotations

import json
import time
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

import pytest

from experiments.business import runtime, timing_overlay
from experiments.business import timing as t

KEY = "4912aa11" * 4


def duration(target="normal", amount=200_000):
    """A 1ms background RPC, 0.6ms of which is inside the server."""

    def delta(segment):
        return amount if segment == target else 0

    c, s = delta("client_before"), delta("client_after")
    first, body, last = delta("server_before"), delta("handler") + 600, delta("server_after")
    total = first + body + last
    rpc = total + delta("rpc_residual") + 400
    return {
        "client": {"before_us": c, "after_us": s, "rpc_us": rpc, "total_us": rpc + c + s},
        "server": {"before_us": first, "handler_us": body, "after_us": last, "total_us": total},
    }


def manifest():
    return {
        f"{i:032x}": {"target": target, "sample": duration(target), "recovery": duration()}
        for i, target in enumerate(t.ARMS.values())
    }


def log(side, key=KEY):
    return (json.dumps(dict(side, id=key)) + "\n").encode()


@pytest.mark.parametrize("target", [*t.ARMS.values(), "server_after", "rpc_residual"])
def test_clock_independent(target):
    data = duration(target)
    seen = set()
    pair = t.join(BytesIO(log(data["client"])), BytesIO(log(data["server"])), seen)
    assert pair == data and t.classify(pair) == target
    assert seen == {KEY} and KEY not in json.dumps(t.bands(pair))
    with pytest.raises(ValueError, match="repeated"):
        t.join(BytesIO(log(data["client"])), BytesIO(log(data["server"])), seen)


@pytest.mark.parametrize("key", ["", 0, "f" * 31, "f" * 32, "g" * 32, "F" * 32, None])
def test_no_matching_id(key):
    seen = set()
    with pytest.raises(ValueError):
        t.join(BytesIO(log(duration()["client"])), BytesIO(log(duration()["server"], key)), seen)
    assert not seen


@pytest.mark.parametrize(
    "bad",
    [
        lambda b: b + b,
        lambda b: b.strip(),
        lambda b: b"",
        lambda b: b.replace(b'"id"', b'"id":0,"id"'),
        lambda b: b.replace(b'"id"', b'"target":"T03","id"'),
        lambda b: b.replace(b"1000", b"1001", 1),
        lambda b: b.replace(b"1000", b"1000.0"),
        lambda b: b.replace(b"1000", b"true"),
        lambda b: b.replace(b"1000", b"-1"),
        lambda b: b.replace(b"1000", b"60000001"),
    ],
)
def test_reject_bad_duration_or_partial_log(bad):
    with pytest.raises(ValueError):
        t.join(BytesIO(bad(log(duration()["client"]))), BytesIO(log(duration()["server"])), set())


def test_reject_server_longer_than_rpc():
    with pytest.raises(ValueError, match="incompatible"):
        t.join(BytesIO(log(duration()["client"])), BytesIO(log(duration("handler")["server"])), set())


def test_conservative_classification():
    for amount, expected in (
        (79_000, "normal"),
        (80_000, "uncertain"),
        (178_999, "uncertain"),
        (180_000, "client_after"),
    ):
        assert t.classify(duration("client_after", amount)) == expected
    for extra in (80_000, 200_000):
        mixed = duration("handler")
        mixed["client"]["after_us"] += extra
        mixed["client"]["total_us"] += extra
        assert t.classify(mixed) == "uncertain"


def test_public_measurements_coarsen_short_intervals(tmp_path):
    rows = manifest()
    out = tmp_path / "export"
    assert t.export(rows, out)["transactions"] == 15
    assert json.loads((out / "local/measurements.json").read_bytes()) == rows
    public = [json.loads(p.read_bytes()) for p in (out / "tasks").glob("*.json")]
    assert sum(row["initial"] == {"client_total": "long", "handler": "short"} for row in public) == 3
    assert len(public) == 5
    assert {v for row in public for page in row.values() for v in page.values()} == {"short", "long"}
    assert t.bands(duration("client_after", 120_000))["client"]["after_rpc"] == "uncertain"
    with pytest.raises(FileExistsError):
        t.export(rows, out)


@pytest.mark.parametrize(
    "bad",
    [
        lambda d: d.pop(next(iter(d))),
        lambda d: d.update({KEY: deepcopy(next(iter(d.values())))}),
        lambda d: d.update({"../wrong": d.pop(next(iter(d)))}),
        lambda d: next(iter(d.values())).update({"target": "bogus"}),
        lambda d: next(iter(d.values())).update({"recovery": duration("handler")}),
        lambda d: next(iter(d.values())).update({"sample": duration("server_before")}),
        lambda d: next(iter(d.values()))["sample"]["server"].update({"total_us": 601}),
        lambda d: next(iter(d.values()))["sample"]["client"].update({"id": KEY}),
    ],
)
def test_private_integrity(tmp_path, bad):
    rows = manifest()
    bad(rows)
    with pytest.raises(ValueError):
        t.export(rows, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_only_local_and_disjoint(tmp_path):
    with pytest.raises(ValueError):
        t.exercise("http://127.0.0.1:5@host", tmp_path, 1)
    with pytest.raises(ValueError):
        t.exercise("http://127.0.0.1:5", tmp_path, 0)
    with (
        pytest.raises(ValueError),
        runtime.services(tmp_path, tmp_path / "c", tmp_path / "log", amounts=True, timed=True),
    ):
        pytest.fail("conflicting experiments")
    checkout = tmp_path / timing_overlay.upstream.CHECKOUT
    checkout.mkdir(parents=True)
    (checkout / "main.go").write_text("unmodified")
    with pytest.raises(ValueError):
        timing_overlay.install(tmp_path)


def test_lifecycle(tmp_path, monkeypatch):
    calls = []
    control = tmp_path / "probe.control"
    events = tmp_path / "events.jsonl"
    events.touch()

    def fake(url, *, sandbox):
        assert sandbox
        mode = None
        if control.exists():
            case, ts = control.read_text().split()
            mode = (case, time.time() - int(ts) > 60)
        calls.append(mode)
        data = duration(t.ARMS[mode[0]] if mode and not mode[1] else "normal")
        for side in data:
            with (tmp_path / (side + ".jsonl")).open("ab") as f:
                f.write(log(data[side], f"{len(calls):032x}"))
        return SimpleNamespace(duration_seconds=1.0)

    monkeypatch.setattr(t, "run_once", fake)
    checked = []
    monkeypatch.setattr(t, "_verify", lambda case, p, e: checked.append(case))
    rows = t.exercise("http://127.0.0.1:5678", tmp_path, 2)
    t.validate(rows)
    assert checked == ["B00"] * 25 and len(rows) == 10
    assert calls[0] is None and calls[2:21:2] == [None] * 10
    assert calls[-4:] == [(a, True) for a in list(t.ARMS)[1:]]
    assert not control.exists()
    with pytest.raises(ValueError, match="fresh"):
        t.exercise("http://127.0.0.1:5678", tmp_path, 2)


def test_cleanup_on_failed_probe(tmp_path, monkeypatch):
    control = tmp_path / "probe.control"

    monkeypatch.setattr(t.secrets.SystemRandom, "shuffle", lambda self, values: values.reverse())

    def fail_on_arm(url, *, sandbox):
        if control.exists():
            raise RuntimeError("incomplete order")
        for side, data in duration().items():
            (tmp_path / (side + ".jsonl")).write_bytes(log(data))
        (tmp_path / "events.jsonl").touch()
        return SimpleNamespace(duration_seconds=1.0)

    monkeypatch.setattr(t, "run_once", fail_on_arm)
    monkeypatch.setattr(t, "_verify", lambda *args: None)
    with pytest.raises(RuntimeError, match="incomplete order"):
        t.exercise("http://127.0.0.1:5678", tmp_path, 1)
    assert not control.exists()
