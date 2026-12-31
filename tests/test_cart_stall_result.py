import io
from types import SimpleNamespace

import pytest

from scripts import cart_stall_result as t


def test_real_observations():
    data = t.verified()
    assert data["smoke"]["quality"]
    d = data["formal"]
    assert d["quality"] and d["advance"]
    assert d["counts"]["execution"]["B"] == {"A": 16}
    assert sum(w["short_but_late"] for w in d["windows"]) == 16
    assert d["rules"] == list(t.METHODS[1:])
    assert d["rows"][4]["redis_us"] == d["rows"][12]["redis_us"] == 3
    assert d["rows"][4]["round_ms"] < 1
    assert d["rows"][12]["round_ms"] > 280


def test_controller_never_takes_target_from_worker(tmp_path, monkeypatch):
    calls = []

    def run(op, cid, timeout):
        calls.append((op, cid))
        return cid.encode()

    monkeypatch.setattr(t.host, "docker", run)
    monkeypatch.setattr(t.host, "state", lambda _: True)
    monkeypatch.setattr(
        t.host, "time", SimpleNamespace(sleep=lambda _: None, perf_counter_ns=lambda: 1)
    )
    records = b'ARM 1\nSENT 1\nROW {"row":{"seq":1,"arm":"H"}}\nARM 2\nSENT 2 bad-id\n'
    proc = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(records))
    with pytest.raises(RuntimeError, match="unexpected worker event"):
        t.host.supervise(proc, {"A": "newA", "B": "newB"}, t.host.PILOT, tmp_path)
    assert calls == [("pause", "newA"), ("unpause", "newA")]
    assert proc.stdin.getvalue() == b"OK 1\nDONE 1\nOK 2\n"


def sample(i, arm):
    active = arm != "H"
    t1 = 240 if arm == "B" else 1
    r = {
        "seq": i,
        "arm": arm,
        "control_ms": 300,
        "ack_ms": 25,
        "ping_ms": t1,
        "round_ms": t1,
        "redis_us": 41,
        "limit_ms": 3000,
        "client_ms": 550 if active else 310,
        "server_ms": 548 if active else 308,
        "drift_ns": 100,
        "empty": True,
        "code": "OK",
        "clean": True,
        "http": 200,
        "skew_ms": 0.01,
    }
    ctrl = {
        "seq": i,
        "arm": arm,
        "confirmed": active,
        "ns": [12 if active else None, 20, 300000000, 540000000, 550000000],
    }
    return r, ctrl


def test_rounds_and_unmeasured():
    rows, controls = zip(
        *(sample(i, a) for i, a in enumerate(t.host.FORMAL, 1)), strict=True
    )
    result = t.evaluate(rows, controls, True)
    assert result["quality"] and result["advance"]
    assert result["counts"]["execution"]["B"] == {"A": 16}
    assert result["counts"]["ping"]["H"] == {"H": 36}
    row = next(r for r in rows if r["arm"] == "B")
    row["redis_us"] = None
    stopped = t.evaluate(rows, controls, True)
    assert stopped["issues"] == [row["seq"]] and not stopped["advance"]
    assert stopped["counts"]["execution"]["B"] == {"A": 15, "?": 1}
    assert sum(w["short_but_late"] for w in stopped["windows"]) == 15


def test_no_labels_in_decision_and_thresholds():
    row, ctrl = sample(1, "A")
    assert t.checked(row, ctrl)
    assert not t.checked(row, {**ctrl, "confirmed": False})
    assert not t.checked({**row, "code": "DEADLINE_EXCEEDED"}, ctrl)
    r = {**row, "ping_ms": 100, "round_ms": 99.99, "redis_us": 100000, "client_ms": 450}
    assert (
        t.answers(r)
        == t.answers({**r, "arm": "B"})
        == {"execution": "B", "round_trip": "A", "ping": "B", "agreement": "?"}
    )
    assert set(t.answers({**r, "client_ms": 449.99}).values()) == {"H"}
