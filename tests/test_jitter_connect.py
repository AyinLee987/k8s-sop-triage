"""R318 capture and scoring checks. The generated meter imports only test doubles for I/O."""

import builtins
import json
import struct
from types import SimpleNamespace

import pytest

from experiments.business import jitter_connect as j

PORTS = j.clocks.p.fixture.PORTS
NAMES = sorted(PORTS)
NS = 10**9


def _capture(platform="linux"):
    pods = [
        {
            "metadata": {"namespace": "boutique", "labels": {"app": name}},
            "spec": {
                "containers": [{"livenessProbe": {"grpc": {"port": PORTS[name]}}}]
            },
            "status": {"podIP": f"10.244.0.{i + 4}"},
        }
        for i, name in enumerate(NAMES)
    ]
    trace = []
    now = 0

    def sleep(seconds):
        nonlocal now
        now += round(seconds * NS)

    def wall():
        trace.append("wall")
        return 100 * NS + now

    def mono():
        trace.append("mono")
        return now

    class FakeSocket:
        def __init__(self, family, kind):
            assert (family, kind) == (2, 1)
            self.index = trace.count("connect")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            trace.append("close")

        def settimeout(self, seconds):
            assert seconds == 1

        def connect(self, endpoint):
            i = self.index % len(NAMES)
            assert endpoint == (f"10.244.0.{i + 4}", PORTS[NAMES[i]])
            trace.append("connect")
            sleep(0.002)
            if self.index == 0:
                raise TimeoutError

        def getsockopt(self, level, opt, length):
            assert (level, opt, length) == (6, 11, 256)
            assert trace[-3:] == ["connect", "mono", "wall"]
            trace.append("info")
            if self.index == 1:
                raise OSError
            if self.index == 2:
                return bytes(103)
            if self.index == 3:
                return 1
            raw = bytearray(104 if self.index == 4 else 232)
            raw[0] = 1
            struct.pack_into("=I", raw, 68, 12_345)
            struct.pack_into("=I", raw, 100, 7 if self.index == 5 else 0)
            return bytes(raw)

    modules = {
        "socket": SimpleNamespace(
            AF_INET=2, SOCK_STREAM=1, IPPROTO_TCP=6, TCP_INFO=11, socket=FakeSocket
        ),
        "time": SimpleNamespace(
            monotonic=lambda: now / NS,
            monotonic_ns=mono,
            time=lambda: 100 + now / NS,
            time_ns=wall,
            sleep=sleep,
        ),
        "sys": SimpleNamespace(platform=platform),
        "json": json,
        "struct": struct,
    }
    output = []
    env = {
        "__builtins__": {
            **vars(builtins),
            "__import__": lambda name, *_: modules[name],
        },
        "print": output.append,
    }
    exec(j.instrument(pods), env)  # noqa: S102 - generated program with fake I/O only
    assert len(output) == 1
    batch = json.loads(output[0])
    assert trace.count("close") == trace.count("connect") == 108
    assert all(trace[i + 1] == "close" for i, v in enumerate(trace) if v == "info")
    assert trace.count("info") == (107 if platform == "linux" else 0)
    return {"before": 99, "after": 233, "elapsed": 134, "batch": batch}


def test_generated_capture_reads_info_only_after_both_clocks_and_before_close():
    cp = _capture()
    b = cp["batch"]
    assert len(b["kernel"]) == len(b["rows"]) == len(b["ticks"]) == 108
    assert [x[2] for x in b["kernel"][:6]] == [None] * 4 + [
        [104, 1, 12345, 0],
        [232, 1, 12345, 7],
    ]
    actual = j.diagnostics(cp, 90, 245)
    bins = actual.pop("bins")
    assert actual == j.clocks.diagnostics(cp, 90, 245)
    assert sum(r["fast"] for r in bins.values()) == 103
    assert sum(r["unknown"] for r in bins.values()) == 5
    assert bins[NAMES[5]]["retransmitted"] == 1
    assert bins[NAMES[0]]["connect_median_ms"] == 2
    assert bins[NAMES[0]]["rtt_median_ms"] == 12.345


def test_other_platform_never_guesses_layout():
    bins = j.diagnostics(_capture("darwin"), 90, 245)["bins"]
    assert all(x["unknown"] == 12 and x["rtt_median_ms"] is None for x in bins.values())


def _batch():
    rows, ticks, kernel = [], [], []
    for turn in range(12):
        for i, name in enumerate(NAMES):
            rows.append([turn, name, True, 2_000_000, 12 * turn + (i + 1) * 0.002])
            start = (100 + turn * 12) * NS + i * 2_000_000
            ticks.append([start, start + 2_000_000])
            kernel.append([turn, name, [104, 1, 2_000, 0]])
    return {
        "before": 99,
        "after": 233,
        "elapsed": 134,
        "batch": {
            "start": 100,
            "end": 232.018,
            "rows": rows,
            "ticks": ticks,
            "kernel": kernel,
        },
    }


@pytest.mark.parametrize(
    ("duration", "rtt", "skew", "expected"),
    [
        (20_000_000, 20_000, 10_000_000, "fast"),
        (20_000_001, 20_000, 0, "unknown"),
        (20_000_000, 20_001, 0, "unknown"),
        (150_000_000, 150_000, -10_000_000, "slow"),
        (149_999_999, 150_000, 0, "unknown"),
        (150_000_000, 149_999, 0, "unknown"),
        (150_000_000, 950_000, 0, "slow"),
        (20_000_000, 150_000, 0, "unknown"),
        (2_000_000, 2_000, 10_000_001, "unknown"),
        (2_000_000, 2_000, -2_000_001, "unknown"),
        (2_000_000, 0, 0, "unknown"),
    ],
)
def test_unrounded_thresholds_and_backward_clock(duration, rtt, skew, expected):
    cp = _batch()
    b = cp["batch"]
    b["rows"][0][3] = duration
    b["ticks"][0][1] = b["ticks"][0][0] + duration + skew
    b["kernel"][0][2][2] = rtt
    s = j.diagnostics(cp, 90, 245)["bins"][NAMES[0]]
    assert s[expected] == (12 if expected == "fast" else 1)
    assert s["slow"] + s["fast"] + s["unknown"] == 12


def test_raw_medians_have_separate_denominators_and_supplement_is_not_upgraded():
    cp = _batch()
    b = cp["batch"]
    b["end"] = 224
    for i in range(0, 108, 9):
        b["kernel"][i][2] = None
        b["rows"][i + 1][2] = False
        b["kernel"][i + 1][2] = None
        b["kernel"][i + 2][2] = [104, 8, 100, 0]
    b["kernel"][0][2] = [104, 1, 150_000, 9]
    b["kernel"][9][2] = [104, 1, 20_000, 0]
    d = j.diagnostics(cp, 90, 245)
    assert d["type"] == "supplement"
    assert d["bins"][NAMES[0]] == {
        "fast": 1,
        "slow": 0,
        "unknown": 11,
        "connect_median_ms": 2,
        "rtt_median_ms": 85,
        "retransmitted": 1,
    }
    failed = d["bins"][NAMES[1]]
    assert (
        failed["unknown"] == 12
        and failed["connect_median_ms"] is failed["rtt_median_ms"] is None
    )
    assert (
        d["bins"][NAMES[2]]["unknown"] == 12
        and d["bins"][NAMES[2]]["rtt_median_ms"] is None
    )


@pytest.mark.parametrize(
    "sample",
    [
        [],
        [103, 1, 1, 0],
        [257, 1, 1, 0],
        [104, True, 1, 0],
        [104, 256, 1, 0],
        [104, 1, -1, 0],
        [104, 1, 2**32, 0],
        [104, 1, 1.5, 0],
        [104, 1, 1, False],
        [104, 1, 1, 2**32],
        [104, 1, 1, 0, 0],
        "unknown",
    ],
)
def test_invalid_kernel_sample_rejected(sample):
    cp = _batch()
    cp["batch"]["kernel"][0][2] = sample
    with pytest.raises(ValueError):
        j.diagnostics(cp, 90, 245)


@pytest.mark.parametrize(
    "change",
    [
        lambda b: b.pop("kernel"),
        lambda b: b["kernel"].pop(),
        lambda b: b["kernel"].reverse(),
        lambda b: b["kernel"][0].__setitem__(0, False),
        lambda b: b["rows"][0].__setitem__(0, False),
        lambda b: b["rows"][0].__setitem__(2, False),
        lambda b: b["rows"][0].__setitem__(3, 10**500),
        lambda b: b["rows"][0].__setitem__(4, True),
        lambda b: b["rows"][0].__setitem__(4, float("nan")),
        lambda b: b["ticks"][0].__setitem__(0, 10**500),
        lambda b: b["ticks"][0].__setitem__(0, 100.0 * NS),
        lambda b: b["ticks"][0].__setitem__(1, 300 * NS),
        lambda b: b["rows"][9].__setitem__(4, 10),
    ],
)
def test_reject_misalignment_invalid_metadata_and_bad_window(change):
    cp = _batch()
    change(cp["batch"])
    with pytest.raises(ValueError):
        j.diagnostics(cp, 90, 245)
