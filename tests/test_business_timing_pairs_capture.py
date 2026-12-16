"""Independent interval fixtures for the loopback two-position Charge controls."""

import json
from types import SimpleNamespace

import pytest

from experiments.business import runtime, timing, timing_pairs
from experiments.business import timing_pairs_capture as capture


def sample(code, amount=200_000, background=1_000):
    # Use the injection digits directly, independent of the lookup table and predictor.
    waits = [amount if str(i) in code else 0 for i in range(1, 7)]
    before, pre, body, after, post, residual = waits
    total = pre + body + post
    rpc = total + residual + background
    return {
        "client": {"total_us": before + rpc + after, "before_us": before, "rpc_us": rpc, "after_us": after},
        "server": {"total_us": total, "before_us": pre, "handler_us": body, "after_us": post},
    }


def manifest():
    return {
        f"{i:032x}": {"target": name, "sample": sample(code), "recovery": sample("T00")}
        for i, (code, name) in enumerate(timing_pairs.ARMS.items())
    }


@pytest.mark.parametrize("code", timing_pairs.ARMS)
def test_disjoint_intervals_and_observations(code):
    data = sample(code)
    expected = timing_pairs.ARMS[code]
    assert sum(timing.intervals(data).values()) == data["client"]["total_us"]
    assert capture.classify(data) == expected
    assert timing.classify(data) == ("uncertain" if code.startswith("P") else expected)
    pages = capture.bands(data)
    assert pages["residual"]["rpc_uncovered"] == ("long" if "6" in code else "short")
    assert all(set(pages[k]) == set(v) for k, v in timing_pairs.PAGES.items())
    assert timing_pairs.investigate(pages["initial"], pages.get, "client_plus")["decision"] == expected


@pytest.mark.parametrize(
    "code,amount,background",
    [
        ("P13", 179999, 0),
        ("P25", 200000, 80001),
        ("P14", 240001, 0),
        ("P23", 280000, 1),
        ("T03", 400000, 0),
        ("P136", 200000, 0),
        ("P25", 200000, 200000),
    ],
)
def test_outside_fixed_delay_contract(code, amount, background):
    assert capture.classify(sample(code, amount, background)) == "uncertain"


def test_accepted_boundaries():
    assert capture.classify(sample("P14", 180000, 80000)) == "client_before+client_after"
    assert capture.classify(sample("P36", 240000, 0)) == "handler+rpc_residual"


@pytest.mark.parametrize("edit", ["missing", "mislabeled", "stale", "bad_clock", "double_count", "unbalanced"])
def test_reject_before_export(tmp_path, edit):
    rows = manifest()
    key = next(k for k, v in rows.items() if v["target"] == "handler+rpc_residual")
    item = rows[key]
    if edit == "missing":
        rows.pop(key)
    if edit == "mislabeled":
        item["sample"] = sample("T03")
    if edit == "stale":
        item["recovery"] = sample("T01")
    if edit == "bad_clock":
        item["sample"]["client"].update(rpc_us=1, total_us=1)
    if edit == "double_count":
        item["sample"]["server"]["total_us"] += 1
    if edit == "unbalanced":
        rows["a" * 32] = item
    with pytest.raises(ValueError):
        capture.export(rows, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("repeats", [-1, 0, 31, True, 2.5])
def test_invalid_count_fails_before_build(tmp_path, repeats):
    with pytest.raises(ValueError):
        capture.collect(tmp_path, tmp_path / "run", repeats, trace=True)
    assert not (tmp_path / "run").exists()


def test_requires_pinned_sources_and_setup(tmp_path):
    with pytest.raises(ValueError):
        capture.collect(None, tmp_path / "run", 1)
    with pytest.raises(ValueError):
        capture.collect(tmp_path, tmp_path, 1)
    with pytest.raises(ValueError):
        runtime.build(tmp_path, trace_timing=True)


def test_expired_pairs_and_recovery(tmp_path, monkeypatch):
    calls = []
    control = tmp_path / "probe.control"
    (tmp_path / "events.jsonl").touch()
    monkeypatch.setattr(timing.time, "time", lambda: 1000)

    def fake(url, *, sandbox):
        assert sandbox and url == "http://127.0.0.1:4500"
        code, stamp = control.read_text().split() if control.exists() else ("T00", "1000")
        calls.append((code, stamp))
        for side, row in sample(code if stamp == "1000" else "T00").items():
            with (tmp_path / (side + ".jsonl")).open("ab") as stream:
                stream.write((json.dumps(dict(id=f"{len(calls):032x}", **row)) + "\n").encode())
        return SimpleNamespace(duration_seconds=1)

    monkeypatch.setattr(timing, "run_once", fake)
    monkeypatch.setattr(timing, "_verify", lambda *args: None)
    observed = []
    rows = timing._exercise(
        "http://127.0.0.1:4500", tmp_path, 1, timing_pairs.ARMS, capture.classify, observed.append
    )
    assert len(observed) == len(calls) == 66 and not control.exists()
    assert calls[0:45:2] == [("T00", "1000")] * 23
    assert set(calls[1:45:2]) == {(k, "1000") for k in timing_pairs.ARMS}
    assert calls[45:] == [(k, "939") for k in timing_pairs.ARMS if k != "T00"]
    out = tmp_path / "run"
    summary = capture.export(rows, out)
    assert summary["tasks"] == 22 and summary["transactions"] == 66 and summary["expired"] == 21
    assert len(list((out / "tasks").iterdir())) == 22
    for k, row in rows.items():
        pages = json.loads((out / "tasks" / (k + ".json")).read_bytes())
        assert pages == capture.bands(row["sample"])
        assert {v for page in pages.values() for v in page.values()} <= {"short", "long"}
