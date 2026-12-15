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
from experiments.business import timing_review as review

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


@pytest.mark.parametrize("target", [*t.ARMS.values(), "server_after", "rpc_residual"])
def test_reveal_one_page_at_a_time(target):
    pages = t.bands(duration(target))
    order = []

    def query(page):
        order.append(page)
        return pages[page]

    a = review.investigate(pages["initial"], query, "client_first")
    assert a["decision"] == target
    if target in ("normal", "handler"):
        assert order == []
    elif target in ("client_before", "client_after"):
        assert order == ["client"]
    else:
        assert order == ["client", "server"]
    assert [s["page"] for s in a["steps"]] == ["initial", *order]
    assert "network" not in json.dumps(a)


def test_identical_initial_evidence():
    visible = t.bands(duration("client_after"))["initial"]

    def forbidden(page):
        pytest.fail(f"read ahead into {page}")

    report = review.investigate(visible, forbidden, "initial")
    assert report["decision"] is None and len(report["steps"][0]["remaining"]) == 5
    for name in report["steps"][0]["remaining"]:
        assert t.bands(duration(name))["initial"] == visible
    for page in (None, {}, dict(visible, target="client_after"), dict(visible, handler="uncertain")):
        assert review.investigate(page, forbidden, "server_first")["stop"] == "incomplete"
    assert (
        review.investigate(dict(visible, client_total="short", handler="long"), forbidden, "server_first")[
            "stop"
        ]
        == "inconsistent"
    )
    assert review.investigate(visible, lambda _: None, "client_first")["stop"] == "incomplete"
    bad = dict(t.bands(duration("client_after"))["client"], before_rpc="long")
    assert review.investigate(visible, lambda _: bad, "client_first")["stop"] == "inconsistent"


def test_replay_no_private_read_until_decisions(tmp_path, monkeypatch):
    out = tmp_path / "data"
    t.export(manifest(), out)
    actions = []
    original_read = review.read_response

    def track(path):
        actions.append(path.name)
        return original_read(path)

    real_investigator = review.investigate

    def run(*args):
        actions.append("review")
        return real_investigator(*args)

    monkeypatch.setattr(review, "read_response", track)
    monkeypatch.setattr(review, "investigate", run)
    result = review.replay(out)
    assert actions[-2:] == ["measurements.json", "summary.json"] and actions.count("review") == 25
    assert result["plans"]["initial"] == {"correct": 2, "wrong": 0, "abstained": 3, "queries": 0}
    assert result["plans"]["client_first"]["queries"] == 4
    assert result["plans"]["server_first"]["queries"] == 5
    assert result["plans"]["client_first"]["correct"] == result["plans"]["server_first"]["correct"] == 5
    assert all(row["wrong"] == 0 for row in result["plans"].values())
    assert "5 道本地题" in review.render(result)
    p = out / "tasks" / ("0" * 32 + ".json")
    p.write_text(json.dumps(t.bands(duration("client_after"))))
    with pytest.raises(ValueError, match="disagree"):
        review.replay(out)


def test_extended_balanced_and_duplicate_import(tmp_path):
    rows = manifest()
    for i, target in enumerate(("rpc_residual", "server_after"), 5):
        rows[f"{i:032x}"] = {"sample": duration(target), "recovery": duration(), "target": target}
    out = tmp_path / "lab"
    with pytest.raises(ValueError):
        t.validate(rows)
    assert t.export(rows, out, extended=True)["transactions"] == 21
    result = review.replay(out)
    assert result["conditions"] == 7 and "服务端计时结束后" in review.render(result)
    a, b = (result["plans"][name] for name in ("client_first", "server_first"))
    assert a == b == {"correct": 7, "wrong": 0, "abstained": 0, "queries": 8}
    for i, (ticket, row) in enumerate(list(rows.items()), 20):
        key = f"{i:032x}"
        rows[key] = row
        (out / "tasks" / (key + ".json")).write_bytes((out / "tasks" / (ticket + ".json")).read_bytes())
    (out / "local" / "measurements.json").write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="this run"):
        review.replay(out)


def test_native_trace_comparison_after_lookup(tmp_path):
    rows = manifest()
    clean = {m: 100_000 for m in review.NATIVE_METRICS}
    pairs = {}
    for key, item in rows.items():
        c = item["sample"]["client"]
        observed = {
            "place_client": c["total_us"] * 1000,
            "place_server": c["total_us"] * 1000,
            "charge_client": c["rpc_us"] * 1000,
        }
        pairs[key] = {"sample": observed, "recovery": clean}
    trace = {"paired_orders": 15, "spans": 45, "unit": "nanoseconds", "tickets": pairs}
    out = tmp_path / "run"
    t.export(rows, out, trace=trace)
    result = review.replay(out)
    assert result["native"]["patterns"]["长 / 长 / 短"] == {"client_before": 1, "client_after": 1}
    assert result["native"]["medians_ms"]["client_before"] == [201, 201, 1]
    assert "45 段调用" in review.render(result)
    pairs[next(iter(rows))]["recovery"]["unknown"] = 1
    (out / "local" / "otel.json").write_text(json.dumps(trace))
    with pytest.raises(ValueError, match="this run"):
        review.replay(out)
    with pytest.raises(ValueError, match="span fields"):
        review._native(trace, rows, t.run_summary(rows, False, trace))
