"""Reject extra, replaced and stale memory series without changing CPU or networking columns."""

from copy import deepcopy

import pytest
from metric_memory_replay import INVALID, MEM, POD, cpu, line, row, sample

from scripts import pod_metrics as m


@pytest.mark.parametrize("mode", INVALID)
def test_bad_gauge_never_masquerades_as_a_real_measurement(mode):
    cells = row(mode)
    assert cells[6].startswith("- / ")
    if mode in ("empty_spec", "duplicate_spec"):
        assert cells[4:6] == ["-", "-"]  # The same malformed Pod inventory also invalidates CFS.
    else:
        assert cells[4:6] == ["5%（5/100）", "6%"]


@pytest.mark.parametrize(
    "mode,value",
    [
        ("lower", "2 / 16"),
        ("zero", "0 / 16"),
        ("scientific", "6 / 16"),
        ("steady", "6 / 16"),
        ("not_declared", "6 / 16"),
        ("reverse", "11 / 256"),
        ("two", "11 / 256"),
    ],
)
def test_display_the_latest_working_set_and_allow_a_decrease(mode, value):
    assert row(mode)[6] == value


def test_rejected_gauge_does_not_require_more_cpu_samples_or_change_the_parse_result():
    pod, a, b = sample("extra")
    saved = deepcopy((a, b))
    assert m.stale([pod], a, b) == []
    assert b[pod["name"]][MEM][0] == 78 * 1048576
    text = m.table([pod], a, b, 15)
    assert "- / 16" in text and "78 / 16" not in text and "/proxy" not in text
    assert "200 | 500" in text
    assert (a, b) == saved


@pytest.mark.parametrize("identity", ["/worker", "  "])
def test_never_add_the_same_cgroup_under_two_names_or_blank_groups(identity):
    pod = {**POD, "containers": ["worker", "other"]}
    first = m.parse(line(ts=10) + line("other", ts=10, identity=identity), "bench")
    second = m.parse(line(ts=20) + line("other", ts=20, identity=identity), "bench")
    assert "- / 16" in m.table([pod], first, second, 15)


def test_appropriate_network_and_cpu_rows_survive_bad_memory():
    def snapshot(i):
        net = f'container_network_receive_packets_total{{namespace="bench",pod="demo-a",interface="eth0"}} {i * 51} {1000000 + i * 15000}\n'
        return m.parse(
            cpu(i) + net + line(ts=1000000 + i * 15000) + line("zombie", ts=1000000 + i * 15000), "bench"
        )

    cells = m.table([POD], snapshot(0), snapshot(1), 15).splitlines()[2]
    assert "200 | 500" in cells and "- / 16 | 51/-" in cells
