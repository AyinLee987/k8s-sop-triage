"""A warning in a raw namespace receipt need not apply to the observed process."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_redis_current_replay import (
    COMPETING,
    GOOD,
    OLD,
    WARNING,
    fixture,
    run,
    tools_for,
)

from triage import redis_events
from triage.agents import redis_auth_review, sop_steps


@pytest.mark.parametrize("mode", [*OLD, *COMPETING, *GOOD])
def test_current_process_boundary(mode):
    row = run(mode)
    assert row["shown"] == row["runtime"] == int(mode in GOOD)
    assert row["unresolved"] == int(mode in OLD)
    assert row["competing"] == int(mode in COMPETING)
    assert row["replies"] == 1


@pytest.mark.parametrize("mode", [*OLD, *COMPETING, *GOOD])
def test_review_branch_and_main_collection_use_the_same_warnings(mode):
    tools = tools_for(fixture(mode))
    overview = tools.overview()
    before = tools.get_events(object_name="redis")
    copy = deepcopy(before)
    assert WARNING in str(before)
    dep = sop_steps.follow_dependency(tools, overview)
    assert (WARNING in str(dep)) == (mode in GOOD)
    assert redis_auth_review.dependency(dep, NS) == ("probe" if mode in GOOD else None)
    assert before == copy
    if mode not in COMPETING:
        tools = tools_for(fixture(mode))
        ab = sop_steps.find_abnormal(tools.overview())[0]
        ev = sop_steps.collect_branch_evidence(tools, ab)
        assert (WARNING in str(ev)) == (mode in GOOD)


def test_mixed_timeline_does_not_remove_mounts_or_overwrite_original_warning():
    tools = tools_for(fixture("equal"))
    view = sop_steps.follow_dependency(tools, tools.overview())
    current = view["events"]["events"][0]
    previous = {**current, "time": "2026-11-20T10:04:59.999999999Z"}
    mount = {**previous, "reason": "FailedMount", "message": "volume unavailable"}
    packet = {**view["events"], "events": [previous, mount, current]}
    copy = deepcopy(packet)
    assert redis_events.select(packet, view["pods"], view["workload"], NS)["events"] == [mount, current]
    assert packet == copy


@pytest.mark.parametrize(
    "case", ["absent", "malformed", "unknown_ready", "bad_time", "shortened", "inconsistent", "bad_restart"]
)
def test_unverifiable_summaries_do_not_supply_current_redis_warnings(case):
    tools = tools_for(fixture("plain"))
    view = sop_steps.follow_dependency(tools, tools.overview())
    pod = view["pods"][0]
    event = view["events"]["events"][0]
    if case == "absent":
        pod["containers"] = []
    elif case == "malformed":
        pod["containers"] = [None]
    elif case == "unknown_ready":
        pod["ready"] = None
    elif case == "bad_time":
        event["time"] = None
    elif case == "inconsistent":
        pod["containers"][0]["ready"] = True
    elif case == "bad_restart":
        pod["containers"][0]["restarts"] = True
    else:
        del pod["containers"][0]["running_since"]
    assert not redis_events.current_container(pod, "redis", event=event)
    assert redis_auth_review.dependency(view, NS) is None
