from copy import deepcopy

import pytest

from scripts import rpc_split_audit as a


def test_interruption_before_first_probe_requires_all_six_files(tmp_path):
    for name in ("instances.json", "control.json", "baseline.json", "finish"):
        (tmp_path / name).touch()
    (tmp_path / "fault.txt").write_text("ValueError: source workload changed\n")
    events = [
        "00:00:00 confirmed, waiting 600s",
        "00:07:31 restoring",
        "00:07:32 verify_recovered ok",
        "00:07:33 home_latency ok",
        "00:07:34 verify_healthy ok",
        "00:07:35 home_latency ok",
        "00:07:36 failed",
    ]

    def seal():
        (tmp_path / "status").write_text(
            "".join(
                "2026-12-31T" + event[:8] + "Z" + event[8:] + "\n" for event in events
            )
        )
        return {f.name: a.sha(f) for f in tmp_path.iterdir()}

    check = a.previous.prev.interruption_window
    start, stop = check(tmp_path, seal(), control=True, instances=True)
    assert stop - start == 451
    with pytest.raises(ValueError):
        check(tmp_path, seal(), control=True)
    (tmp_path / "instances.json").unlink()
    with pytest.raises(ValueError):
        check(tmp_path, seal(), control=True, instances=True)
    (tmp_path / "instances.json").touch()
    events.insert(1, "00:07:30 first probe read")
    with pytest.raises(ValueError):
        check(tmp_path, seal(), control=True, instances=True)


def test_sealed_files(tmp_path):
    for f in a.FILES:
        if f != "instances.json":
            (tmp_path / f).write_text(f)
    a.h.put(tmp_path / "instances.json", ["a" * 64, "b" * 64])
    data = {n: a.sha(tmp_path / n) for n in a.FILES}
    a.h.put(tmp_path / "complete.json", data)
    labels = (
        "preflight passed",
        "healthy comparison",
        "clean_slate ok",
        "settle ok",
        "confirmed, waiting 600s",
        "first probe read",
        "collect",
        "observations paired",
        "ready",
        "restoring",
        "verify_recovered ok",
        "recovered",
    )
    (tmp_path / "status").write_text("".join(f"t {v}\n" for v in labels))
    assert a.sealed(tmp_path) == a.h.digest(data)
    (tmp_path / "until").write_text("edited")
    with pytest.raises(ValueError):
        a.sealed(tmp_path)


def test_resource_projection():
    head = "以下是本次实时测得的 Pod 汇总指标。\n| Pod | Age | CPU 用量(m, 窗口) | CPU 上限(m) | 被限流周期占比(窗口) |\n|---|---|---|"
    rows = [
        f"| {name}-12345678-abcde |x|4|30|5%（3/60）|A|B|C|D|E|"
        for name in sorted(a.ticket.probe.SERVICES)
    ]
    text = head + "\n" + "\n".join(rows)
    x = a.resources(text)
    assert len(x) == 15 and "abcde" not in a.h.encode(x)
    for bad in (
        text + "\n" + rows[0],
        text.replace("-abcde", ""),
        text.replace("|4|", "|id|"),
        text.replace("CPU", "threads"),
        text.replace(rows[-1], ""),
    ):
        with pytest.raises(ValueError):
            a.resources(bad)


def test_invalid_clock_is_missing(monkeypatch):
    info = {
        "initial": "a" * 64,
        "final": "a" * 64,
        "begin": 1,
        "end": 2,
        "connections": {"missing": "unknown"},
    }
    assert a.connection(info, 1, 2)[0] is None
    info["connections"] = {"version": 4}
    monkeypatch.setattr(a.previous, "margins", lambda *args: {})

    def reject(*args):
        raise ValueError()

    monkeypatch.setattr(a.previous.meter, "diagnostics", reject)
    assert a.connection(info, 1, 2)[1]["status"] == "unverified"
    with pytest.raises(ValueError):
        a.connection(info, 1, 3)
    with pytest.raises(ValueError):
        a.connection({**info, "final": "b" * 64}, 1, 2)


@pytest.mark.parametrize("n", [2, 30])
def test_count_before_publishing(n):
    calls = [
        ["business", 0, 0, stamp, 0, True, True, stamp + 25, 25, [[2, 7, True]]]
        for stamp in [5, *range(1000, 1000 + n)]
    ]
    calls.extend(
        [
            ["health", 0, 0, stamp, 0, True, True, stamp + 1, 1, []]
            for stamp in (1, 1000)
        ]
    )
    r = {"events": calls, "begin": 1e-6, "end": 0.001}
    r["modes"] = a.fixture.activity(calls, r["begin"], r["end"], "H01")
    modes, view = a.business(r, "H01")
    assert modes["business"]["eligible_n"] == n
    assert (view is not None) == (n >= 30)
    bad = deepcopy(r)
    bad["modes"]["business"]["calls"] += 1
    with pytest.raises(ValueError):
        a.business(bad, "H01")
