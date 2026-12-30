"""R318. Cross-check each timed connection with its own Linux TCP_INFO snapshot."""

from math import isfinite
from statistics import median

from experiments.business import probe_timing_clocks as clocks
from triage.redecision import require

_ESTABLISHED = 1
_BUFFER = 256
_MINIMUM = 104
_CLOCK_NS = 10_000_000

# Run inside the Linux load generator. Store the ABI length, not a platform guess.
# The multi-byte fields in linux/tcp.h are native-endian unsigned 32-bit values.
_INFO = f"""import struct, sys
def info(stream):
    if sys.platform != "linux":
        return None
    try:
        raw=stream.getsockopt(socket.IPPROTO_TCP,socket.TCP_INFO,{_BUFFER})
        if type(raw) is not bytes or not {_MINIMUM}<=len(raw)<={_BUFFER}:
            return None
        rtt,=struct.unpack_from("=I",raw,68)
        retrans,=struct.unpack_from("=I",raw,100)
        return [len(raw),raw[0],rtt,retrans]
    except (AttributeError,OSError,ValueError,TypeError,OverflowError,struct.error):
        return None
"""


def instrument(pods):
    """Reuse the fixed R316 target list and sample TCP_INFO after both stop times."""
    program = clocks.instrument(pods)
    tick = "            ticks.append([wall,time.time_ns()])"
    for old, new in (
        ("ticks=[]", "ticks=[]\nkernel=[]"),
        (
            tick,
            tick
            + "\n            kernel.append([turn,name,info(stream) if ok else None])",
        ),
        ("rows=rows,ticks=ticks", "rows=rows,ticks=ticks,kernel=kernel"),
    ):
        require(program.count(old) == 1)
        program = program.replace(old, new)
    return _INFO + program


def _number(value):
    # time_ns() and monotonic_ns() use signed 64-bit clocks. Reject malformed
    # JSON integers before computing offsets or converting them to seconds.
    if type(value) is int:
        return -(2**63) <= value < 2**63
    return type(value) is float and isfinite(value)


def _validate(cp, first, last):
    require(type(cp) is dict and type(cp.get("batch")) is dict)
    batch = cp["batch"]
    require(
        all(
            _number(v)
            for v in (
                first,
                last,
                cp.get("before"),
                cp.get("after"),
                cp.get("elapsed"),
                batch.get("start"),
                batch.get("end"),
            )
        )
    )
    size = clocks.p.N * len(clocks.p.fixture.PORTS)
    for k in ("rows", "ticks", "kernel"):
        require(type(batch.get(k)) is list and len(batch[k]) == size)
    for row, tick, item in zip(
        batch["rows"], batch["ticks"], batch["kernel"], strict=True
    ):
        require(
            type(row) is list
            and len(row) == 5
            and type(row[0]) is int
            and type(row[1]) is str
            and _number(row[3])
            and _number(row[4])
        )
        require(type(tick) is list and len(tick) == 2 and all(map(_number, tick)))
        require(
            type(item) is list
            and len(item) == 3
            and type(item[0]) is int
            and type(item[1]) is str
            and item[:2] == row[:2]
        )
        sample = item[2]
        if sample is not None:
            require(row[2] is True and type(sample) is list and len(sample) == 4)
            require(all(type(x) is int for x in sample))
            length, state, rtt, retrans = sample
            require(_MINIMUM <= length <= _BUFFER and 0 <= state <= 255)
            require(0 <= rtt < 2**32 and 0 <= retrans < 2**32)
    return batch


def diagnostics(cp, first, last):
    """Retain R316 batch status. Medians use raw successful durations and available RTTs.

    RTT samples require an established socket and a positive estimate. Retransmission
    and clock checks affect bins only, never censor either median.
    """
    batch = _validate(cp, first, last)
    result = clocks.diagnostics(cp, first, last)
    bins = {}
    times = {}
    for name, view in result["tcp"].items():
        times[name] = []
        bins[name] = {
            "fast": 0,
            "slow": 0,
            "unknown": 0,
            "connect_median_ms": view["median_ms"],
            "rtt_median_ms": None,
            "retransmitted": 0,
        }
    for row, (start, end), (_, name, sample) in zip(
        batch["rows"], batch["ticks"], batch["kernel"], strict=True
    ):
        kind = "unknown"
        duration = row[3]
        if sample is not None:
            _, state, rtt, retrans = sample
            bins[name]["retransmitted"] += int(retrans > 0)
            if state == _ESTABLISHED and rtt > 0:
                times[name].append(rtt)
                if (
                    not retrans
                    and start <= end
                    and abs(end - start - duration) <= _CLOCK_NS
                ):
                    if duration <= 20_000_000 and rtt <= 20_000:
                        kind = "fast"
                    elif duration >= 150_000_000 and rtt >= 150_000:
                        kind = "slow"
        bins[name][kind] += 1
    for name, values in times.items():
        if values:
            bins[name]["rtt_median_ms"] = round(median(values) / 1000, 3)
    return {**result, "bins": bins}
