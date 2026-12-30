"""R316. Per-connection clock diagnostics, with the original acceptance test retained."""

from collections import Counter

from experiments.business import probe_timing_observer as p
from triage.redecision import require


def instrument(pods):
    program = p.program(pods)
    for old, new in (
        ("rows=[]", "rows=[]\nticks=[]"),
        (
            "            t=time.monotonic_ns()",
            "            wall=time.time_ns()\n            t=time.monotonic_ns()",
        ),
        (
            "            duration=time.monotonic_ns()-t",
            "            duration=time.monotonic_ns()-t\n            ticks.append([wall,time.time_ns()])",
        ),
        ("rows=rows)))", "rows=rows,ticks=ticks)))"),
    ):
        require(program.count(old) == 1)
        program = program.replace(old, new)
    return program


def diagnostics(cp, first, last):
    record = cp["batch"]
    rows, ticks = record["rows"], record["ticks"]
    views = p.readings(rows)
    require(len(ticks) == len(rows))
    clock_start, clock_end = record["start"], record["end"]
    begin, finish = cp["before"], cp["after"]
    span = finish - begin
    require(first <= begin <= finish <= last and abs(span - cp["elapsed"]) < 1.5)
    require(begin - 2 <= clock_start < clock_end <= finish + 2)
    require(132 <= rows[-1][-1] < 144)
    diff = []
    uncertain = Counter()
    backwards = 0
    for (turn, name, ok, ns, offset), (start, end) in zip(rows, ticks, strict=True):
        require(type(start) is int and type(end) is int)
        require(first <= start / 1e9 <= last and first <= end / 1e9 <= last)
        if end < start:
            backwards += 1
        if abs(end - start - ns) > 10_000_000:
            uncertain[name] += 1
        if name == max(p.fixture.PORTS):
            diff.append((end / 1e9 - clock_start, offset))
    require(len(diff) == 12)
    steps = [
        [round((wall - prev_wall) - (mono - prev_mono), 6), wall < prev_wall]
        for (prev_wall, prev_mono), (wall, mono) in zip(
            [(0, 0), *diff[:-1]], diff, strict=True
        )
    ]
    for name, x in views.items():
        x["clock_uncertain"] = uncertain[name]
    sensitivity = {
        name: [
            sum(
                service == name and ok and dur > threshold * 1_000_000
                for _, service, ok, dur, _ in rows
            )
            for threshold in (90, 110)
        ]
        for name in views
    }
    length = clock_end - clock_start
    primary = 131 < length < 151 and abs(length - rows[-1][-1]) < 1.5
    if primary:
        # Verify the unchanged batch check on every eligible control.
        original = p.summarize(record)
        require(
            all(
                all(views[k][field] == v for field, v in x.items())
                for k, x in original.items()
            )
        )
    return {
        "type": "primary" if primary else "supplement",
        "host_s": [round(span, 4), round(cp["elapsed"], 4)],
        "guest_s": [round(length, 4), round(rows[-1][-1], 4)],
        "wrong_length": not 131 < length < 151,
        "bad_clock_gap": abs(length - rows[-1][-1]) >= 1.5,
        "round_gap_s": steps,
        "backward_during_connect": backwards,
        "thresholds_90_110": sensitivity,
        "window": [round(clock_start - first, 3), round(clock_end - last, 3)],
        "tcp": views,
    }
