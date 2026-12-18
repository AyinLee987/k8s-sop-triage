"""CPU usage requires all containers. CFS only needs declared containers with a limit."""

from copy import deepcopy

import pytest
from metric_members_replay import cells, sample

from scripts import pod_metrics as metrics


@pytest.mark.parametrize("mode", ["single", "legacy", "per_core"])
def test_single_container_and_legitimate_per_core_usage(mode):
    assert cells(mode) == ["200", "500", "5%（5/100）", "8%"]


@pytest.mark.parametrize("mode", ["both", "reverse", "unlimited"])
def test_cfs_may_omit_an_unlimited_container_without_losing_its_cpu_usage(mode):
    assert cells(mode)[:2] == ["1000", "500"]
    assert cells(mode)[2:] == (["5%（5/100）", "8%"] if mode == "unlimited" else ["50%（100/200）", "32%"])


@pytest.mark.parametrize("mode", ["ghost", "duplicate", "empty", "blank_id", "shared_id", "crossed_id"])
def test_conflicting_membership_is_not_a_saturation_signal(mode):
    assert cells(mode) == ["-", "500", "-", "-"]


@pytest.mark.parametrize("mode", ["ghost_usage", "missing_first", "missing_second"])
def test_incomplete_or_extra_usage_does_not_hide_a_valid_throttling_ratio(mode):
    assert cells(mode) == ["-", "500", "5%（5/100）", "8%"]


def test_unknown_or_missing_cfs_does_not_replace_a_usable_cpu_measurement():
    assert cells("ghost_cfs") == ["200", "500", "-", "-"]
    assert cells("missing_cfs") == ["1000", "500", "-", "-"]
    assert cells("missing_usage") == ["-", "500", "50%（100/200）", "32%"]


@pytest.mark.parametrize("names", [None, True, ["worker", None], [[]], "worker"])
def test_only_absent_inventory_uses_the_legacy_policy(names):
    pod, a = sample("single", 0)
    _, b = sample("single", 1)
    saved = deepcopy((pod, a, b))
    line = metrics.table([{**pod, "containers": names}], a, b, 15).splitlines()[2]
    assert "| - | 500 | - | - |" in line
    assert (pod, a, b) == saved


@pytest.mark.parametrize("names", ["worker", ["worker", "worker"], ["missing"], [{}]])
def test_limited_membership_is_separate_from_usage(names):
    pod, a = sample("single", 0)
    _, b = sample("single", 1)
    line = metrics.table([{**pod, "limited": names}], a, b, 15).splitlines()[2]
    assert "| 200 | 500 | - | - |" in line
