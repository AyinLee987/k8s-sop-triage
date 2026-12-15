"""Synthetic HTTP, checkout RPC and cache traces. No binaries, network or dependency cache."""

import json
from contextlib import nullcontext
from hashlib import sha256
from itertools import count
from operator import setitem
from types import SimpleNamespace

import pytest
from test_business_post_order import rpc

from experiments.business import cart_delay as delay

# Independent per-method segments (application, read, write) in milliseconds.
PROFILES = {
    "D00": ((0, 0, 0),) * 3,
    "D01": ((200, 0, 0),) * 3,
    "D02": ((0, 200, 0), (0, 200, 200), (0, 0, 200)),
    "D03": ((200, 0, 0), (400, 0, 0), (200, 0, 0)),
    "D04": ((100, 100, 0), (100, 100, 100), (100, 0, 100)),
    "D05": ((0, 200, 0), (0, 200, 0), (0, 0, 0)),
    "D06": ((0, 0, 0), (0, 0, 200), (0, 0, 200)),
}
INVALID = (ValueError, RuntimeError)


def _expected(case):
    get, add, empty = PROFILES[case]
    segments = (get, add, get, get, empty, get)
    return {
        "segments_us": [[v * 1000 for v in row] for row in segments],
        "http_ms": {
            "initial": sum(get) + 1,
            "add": sum(add) + 2,
            "cart": sum(get) + 3,
            "checkout": sum(get) + sum(empty) + 4,
            "after": sum(get) + 5,
        },
    }


def _records(case="D04", number=1):
    session = f"b05e0001-1234-4000-a222-{number:012x}"
    correlation = sha256(session.encode()).hexdigest().upper()
    sample = _expected(case)
    cart_get = ("GET", "/cart", 200)
    paths = [cart_get, ("POST", "/cart", 302), cart_get, ("POST", "/cart/checkout", 200), cart_get]
    front = [
        {
            "session": session,
            "message": "request complete",
            "http.req.id": label,
            "http.req.method": method,
            "http.req.path": path,
            "http.resp.status": status,
            "http.resp.took_ms": sample["http_ms"][label],
        }
        for label, (method, path, status) in zip(sample["http_ms"], paths, strict=True)
    ]
    get = ("get", "R")
    operations = [get, ("add", "RW"), get, get, ("empty", "W"), get]
    cart = [
        {
            "op": op,
            "sequence": sequence,
            "correlation": correlation,
            "totalUs": sum(row),
            "readUs": row[1],
            "writeUs": row[2],
        }
        for (op, sequence), row in zip(operations, sample["segments_us"], strict=True)
    ]
    return front, cart


@pytest.mark.parametrize("case", PROFILES)
def test_each_segment_is_matched_to_the_correct_http_request(case):
    front, cart = _records(case)
    identity, http = delay._http([{"message": "request started"}, *front])
    values = delay._cart(cart, identity)
    assert {"http_ms": http, "segments_us": values} == _expected(case)
    delay._check(values, http, case)


def test_identical_http_timings_do_not_validate_a_swapped_cache_trace():
    cache, application = _expected("D02"), _expected("D03")
    assert cache["http_ms"] == application["http_ms"]
    for sample, wrong in [(cache, "D03"), (application, "D02")]:
        with pytest.raises(INVALID):
            delay._check(sample["segments_us"], sample["http_ms"], wrong)


def test_no_skipped_or_extra_completions_or_measurements():
    front, cart = _records()
    identity, _ = delay._http(front)
    for rows, parse in [(front, delay._http), (cart, lambda r: delay._cart(r, identity))]:
        for i in range(len(rows)):
            for bad in (rows[:i] + rows[i + 1 :], [*rows, rows[i]]):
                with pytest.raises(INVALID):
                    parse(bad)
        with pytest.raises(INVALID):
            parse(list(reversed(rows)))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("session", "other"),
        ("session", []),
        ("http.req.id", "cart"),
        ("http.req.id", "  "),
        ("http.req.id", {}),
        ("http.req.path", "/cart"),
        ("http.req.method", "GET"),
        ("http.resp.status", 500),
        ("http.resp.status", 200.0),
        ("http.resp.took_ms", True),
        ("http.resp.took_ms", -1),
        ("http.resp.took_ms", 30_001),
        ("http.resp.took_ms", 400.5),
    ],
)
def test_invalid_or_mismatched_completion(key, value):
    front, _ = _records()
    front[3][key] = value
    with pytest.raises(INVALID):
        delay._http(front)


def test_uniform_but_unrelated_session_is_not_a_probe():
    front, _ = _records()
    for row in front:
        row["session"] = "00000000-1234-4000-a222-000000000001"
    with pytest.raises(INVALID):
        delay._http(front)


@pytest.mark.parametrize(
    ("index", "updates"),
    [
        (1, {"sequence": "WR"}),
        (3, {"op": "empty"}),
        (1, {"extra": 0}),
        (2, {"correlation": "0" * 64}),
        (1, {"totalUs": 199_999}),
        (1, {"readUs": -1}),
        (1, {"writeUs": True}),
        (1, {"totalUs": 300_000.0}),
        (1, {"totalUs": 30_000_001}),
        (0, {"writeUs": 1}),
        (4, {"readUs": 1}),
    ],
)
def test_mismatched_or_impossible_cart_measurement(index, updates):
    front, cart = _records()
    cart[index].update(updates)
    with pytest.raises(INVALID):
        delay._cart(cart, delay._http(front)[0])


@pytest.mark.parametrize(
    "change",
    [
        lambda s, h: s.pop(),
        lambda s, h: s[1].pop(),
        lambda s, h: setitem(s[0], 2, 1),
        lambda s, h: setitem(s[4], 1, 1),
        lambda s, h: setitem(s[0], 1, True),
        lambda s, h: setitem(s[0], 1, 0.5),
        lambda s, h: h.update(initial=True),
        lambda s, h: h.update(add=2.0),
        lambda s, h: h.update(other=0),
        lambda s, h: h.pop("after"),
    ],
)
def test_saved_samples_must_meet_the_same_integrity_checks(change):
    sample = _expected("D00")
    segments, http = sample["segments_us"], sample["http_ms"]
    change(segments, http)
    with pytest.raises(INVALID):
        delay._check(segments, http, "D00")


def test_checkout_includes_both_get_and_clear_and_permits_only_bounded_overhead():
    s = _expected("D01")
    for ms in (398, 500):
        delay._check(s["segments_us"], dict(s["http_ms"], checkout=ms), "D01")
    for ms in (200, 397, 501):
        with pytest.raises(INVALID):
            delay._check(s["segments_us"], dict(s["http_ms"], checkout=ms), "D01")


@pytest.mark.parametrize("us", [180_000, 280_000, 179_999, 280_001])
def test_segment_bounds_are_checked_before_rounding_to_milliseconds(us):
    sample = _expected("D02")
    sample["segments_us"][0][1] = us
    sample["http_ms"]["initial"] = us // 1000
    with nullcontext() if 180_000 <= us <= 280_000 else pytest.raises(INVALID):
        delay._check(sample["segments_us"], sample["http_ms"], "D02")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    control, events = tmp_path / "probe.control", tmp_path / "events.jsonl"
    front, cart = tmp_path / "front.log", tmp_path / "probe.control.measurements"
    for path in (events, front):
        path.write_bytes(b"previous order\n")  # the parser must seek to the current order
    ticks = count(step=3)
    monkeypatch.setattr(delay, "time", SimpleNamespace(time=lambda: 1000, monotonic=lambda: next(ticks)))
    monkeypatch.setattr(
        delay, "secrets", SimpleNamespace(SystemRandom=lambda: SimpleNamespace(shuffle=list.reverse))
    )
    calls = []

    def run(edit=lambda trial: None, repeats=1):
        def probe(url, *, sandbox):
            assert sandbox and url == "offline"
            case, age = "D00", None
            if control.exists():
                case, stamp = control.read_text(encoding="ascii").split()
                age = 1000 - int(stamp)
            calls.append((case, age))
            n = len(calls)
            active = case if age == 0 else "D00"
            http, measurements = _records(active, n)
            rpc_rows = rpc("P00")
            for event in rpc_rows:
                if "session" in event:
                    event["session"] = n
            result = SimpleNamespace(status="ok", stage="done", http_status=200, checkout_unconfirmed=False)
            trial = SimpleNamespace(n=n, front=http, cart=measurements, rpc=rpc_rows, result=result)
            edit(trial)
            for path, rows in [(front, trial.front), (cart, trial.cart), (events, trial.rpc)]:
                with path.open("a", encoding="utf8") as stream:
                    stream.writelines(json.dumps(row) + "\n" for row in rows)
            return result

        monkeypatch.setattr(delay, "run_once", probe)
        return delay.exercise("offline", control, events, repeats)

    return SimpleNamespace(run=run, calls=calls, control=control, cart=cart)


def test_warmup_then_paired_recoveries_then_expired_controls(lab):
    def slow_start(trial):
        if trial.n == 1:
            trial.front[0]["http.resp.took_ms"] = 1000

    result = lab.run(slow_start, repeats=2)
    cases = list(reversed(PROFILES)) * 2
    expected = [("D00", None)]
    for case in cases:
        expected.extend([(case, 0 if case != "D00" else None), ("D00", None)])
    expected.extend((case, 61) for case in PROFILES if case != "D00")
    assert lab.calls == expected and not lab.control.exists()
    assert result == {
        "orders": 35,
        "repeats": 2,
        "samples": [{"case": c, "sample": _expected(c), "recovery": _expected("D00")} for c in cases],
    }


@pytest.mark.parametrize("file", ["control", "cart"])
def test_stale_artifacts_stop_before_first_probe(lab, file):
    path = getattr(lab, file)
    path.write_bytes(b"old")
    with pytest.raises(ValueError, match="fresh"):
        lab.run()
    assert not lab.calls and path.read_bytes() == b"old"


@pytest.mark.parametrize(
    "change",
    [
        lambda t: setattr(t.result, "checkout_unconfirmed", True),
        lambda t: setattr(t.result, "status", "failed"),
        lambda t: setattr(t.result, "stage", "cart"),
        lambda t: setattr(t.result, "http_status", 500),
        lambda t: t.front.pop(),
        lambda t: t.rpc.pop(),
        lambda t: t.cart[2].update(correlation="different"),
        lambda t: setattr(t, "rpc", [dict(r, session=1) if "session" in r else r for r in t.rpc]),
    ],
)
def test_bad_trial_is_not_retried_and_does_not_leave_control(lab, change):
    with pytest.raises(INVALID):
        lab.run(lambda trial: change(trial) if trial.n == 2 else None)
    assert lab.calls == [("D00", None), ("D06", 0)] and not lab.control.exists()


def test_matching_front_and_cart_still_cannot_reuse_the_warmup_session(lab):
    def reuse(trial):
        if trial.n == 2:
            trial.front, trial.cart = _records("D06", 1)

    with pytest.raises(ValueError, match="trial session reused"):
        lab.run(reuse)
    assert len(lab.calls) == 2 and not lab.control.exists()


def test_probe_exception_removes_active_control(lab):
    def fail(trial):
        if trial.n == 2:
            raise TimeoutError("lost response")

    with pytest.raises(TimeoutError):
        lab.run(fail)
    assert len(lab.calls) == 2 and not lab.control.exists()


@pytest.mark.parametrize("number", [3, 16])
def test_recovery_and_expired_orders_must_revert_to_baseline(lab, number):
    def lingering_delay(trial):
        if trial.n == number:
            trial.front, trial.cart = _records("D06", number)

    with pytest.raises(INVALID):
        lab.run(lingering_delay)
    assert len(lab.calls) == number and not lab.control.exists()


@pytest.mark.parametrize("repeats", [True, False, 0, 21, 1.0, "2", None])
def test_verify_rejects_invalid_repetitions_before_copy(tmp_path, monkeypatch, repeats):
    monkeypatch.setattr(delay.upstream, "copy_sources", lambda *a: pytest.fail("unexpected source copy"))
    with pytest.raises(ValueError, match="repetitions"):
        delay.verify(tmp_path, repeats)


@pytest.mark.parametrize("repeats", [1, 20])
def test_verify_uses_only_a_disposable_copy(tmp_path, monkeypatch, repeats):
    calls = []
    monkeypatch.setattr(delay.upstream, "copy_sources", lambda root, src: calls.append((root, src)))
    monkeypatch.setattr(delay, "install", calls.append)
    monkeypatch.setattr(delay.runtime, "offline_build", lambda root, *, post_order: calls.append(root))
    monkeypatch.setattr(delay.runtime, "services", lambda *args: nullcontext("offline"))
    monkeypatch.setattr(delay, "exercise", lambda *args: args)
    url, control, events, n = delay.verify(tmp_path, repeats)
    root = control.parent
    assert calls == [(root, tmp_path.resolve()), root, root] and n == repeats
    assert (url, control, events) == ("offline", root / "probe.control", root / "events.jsonl")
    assert not root.parent.exists()
