"""R173. Check denominators for paired screens and burst-level latency counts."""

from scripts import currency_probe_summary as study


def test_late_requests_count_only_the_original_bursts():
    raw = {"traffic": [], "quotas": {"A": [25, 3000, 3000, 100000]}}
    for k in "AB":
        for i in range(1, 31):
            for j in range(9):
                duration = 26 if i == 2 or k == "B" or j == 0 else 25
                raw["traffic"].append([k, i, j, duration * study.MS, 0, True])
    raw["traffic"].append(["A", 0, 1, 99 * study.MS, 0, True])
    readings = {"n": 7, "slow25": 6, "slow100": 2}
    observation = {
        "quota_m": 25,
        "hits": 32,
        "periods": 93,
        "rpc": {"n": 240, "p50_ns": 25 * study.MS, "p95_ns": 25 * study.MS},
        "probe": readings,
        "tcp": {"n": 30, "slow25": 30, "slow100": 0},
    }
    row = study.trace(1, {"stage": 2, "delay": "A", "A": observation}, raw, "A", True)
    assert row["type"] == "joint" and row["cpu_max_m"] == 30
    assert row["bursts"] == 1 and row["rpc_slow"] == 8
    group = study.group([row, dict(row, eligible=False)], "joint")
    assert group["included"] == 1 and group["scheduled"] == 2
    assert group["probe"] == readings and group["rpc"]["n"] == 240
    assert study.group([row], "stock")["p95_ns"] == []


def test_recovery_vs_original():
    hit = {"hits": [2, 4], "false": [], "none": [1, 3, 5], "both": []}
    held = {"hits": [2], "false": [], "none": [1, 3, 4, 5], "both": []}
    report = {"batch": 1, "bands": {"25": {"probe": hit, "cfs": held, "tcp": hit}}}
    result = study.comparison([report], 25)
    assert result["tcp"]["hits"] == [[1, 2], [1, 4]]
    assert result["cfs"]["hits"] == [[1, 2]]
    assert result["hits_added"] == [] and result["false_added"] == []
    assert result["false_removed"] == [] and result["hits_removed"] == []
