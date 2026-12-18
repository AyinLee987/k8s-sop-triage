"""Two synthetic schedules matching the frontend window counters, not a kernel or request replay.

One runnable queue, no burst. Each nonempty slot starts at its boundary. At exactly
the quota, assume work remains runnable until replenishment. Otherwise it yields.
"""

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from scripts import pod_metrics as m

PERIOD_US = 100_000
QUOTA_US = 2_500
A = [2_500] * 4 + [1_200] * 9
B = [1_600] * 13
REST = [2_500] * 77 + [1_146] * 305 + [1_370] + [0] * 41


def _sample(slots):
    row = m.Metrics()
    labels = {"container": "frontend", "id": "/frontend"}
    timestamp_ms = 1_000 + len(slots) * PERIOD_US // 1_000
    row.add(m.USAGE, labels, sum(slots) / 1_000_000, timestamp_ms)
    row.add(m.PERIODS, labels, float(sum(t > 0 for t in slots)), timestamp_ms)
    row.add(m.THROTTLED, labels, float(slots.count(QUOTA_US)), timestamp_ms)
    return {"frontend": row}


def report():
    pod = {
        "name": "frontend",
        "containers": ["frontend"],
        "limited": ["frontend"],
        "cpu_limit_m": 1_000 * QUOTA_US / PERIOD_US,
        "mem_limit_mi": None,
    }
    schedules = (A + B + REST, B + A + REST)
    tables, waits = [], []
    for slots in schedules:
        assert len(slots) == 450 and sum(slots) == 585_000 and sum(slots[:13]) == 20_800
        tables.append(m.table([pod], _sample([]), _sample(slots), len(slots) * PERIOD_US / 1_000_000))
        waits.append(slots[:13].count(QUOTA_US) * (PERIOD_US - QUOTA_US) // 1_000)
    assert tables[0] == tables[1]
    row = tables[0].splitlines()[2]
    assert "| 13 | 25 | 20%（81/409） |" in row
    prefix_us = 13 * PERIOD_US
    naive_bound_ms = (prefix_us // 1_000) * 20 // 100
    assert waits == [390, 0] and waits[0] > naive_bound_ms
    first = schedules[0]
    return {
        "scope": (
            "单队列无突发的数学反例。用尽配额后若仍需 CPU，则等到下一周期。"
            "聚合表缺少时序，不能据此推算单次请求延迟。这不是内核仿真或实测。"
        ),
        "row": row,
        "same_table": tables[0] == tables[1],
        "window_us": len(first) * PERIOD_US,
        "cpu_us": sum(first),
        "periods": sum(t > 0 for t in first),
        "throttled_periods": first.count(QUOTA_US),
        "prefix_us": prefix_us,
        "prefix_cpu_us": sum(first[:13]),
        "prefix_wait_ms": waits,
        "naive_bound_ms": naive_bound_ms,
    }


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
