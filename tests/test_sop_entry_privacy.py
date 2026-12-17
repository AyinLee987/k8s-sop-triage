"""Opaque startup settings should stay opaque across clipping, cache and diagnostic paths."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_entry_privacy_replay import CHANNELS, EXPECTED, SITES, setup, trial
from sop_startup_replay import EXEC
from sop_worker_cause_replay import build

from triage import entrypoints
from triage.agents import sop_steps, worker_timing
from triage.budget import Budget
from triage.config_privacy import HIDDEN
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools, summarize_container_spec

_MARK = "arbitrary_x"


@pytest.mark.parametrize("site", SITES)
def test_hidden_before_either_model_or_cache_without_changing_independent_facts(site):
    left, counts = trial(site, _MARK)
    right, other = trial(site, _MARK + "_much_longer")
    assert counts == other and left == right and set(left) == set(CHANNELS)
    assert _MARK not in repr(left)
    assert counts["unaffected"] == int(site in EXPECTED)
    assert counts["startup"] == int(site == "crash") and not counts["slow"]
    assert counts["held"] == int(site not in (*EXPECTED, "crash"))


@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("cap", [300, 6000])
def test_also_mask_very_long_arguments_before_the_size_limit(site, cap):
    cluster, tool, args = setup(site, _MARK * 1000)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget(), max_chars=cap)
    first = tools.dispatch(tool, args)
    second = tools.dispatch(tool, args)
    assert "note" in second and tools.budget.tool_calls == 1
    assert _MARK not in repr((first, second, tools._cache, tools.trace.events))
    if cap == 6000:
        assert "truncated" not in first and "error" not in first


@pytest.mark.parametrize(
    "command",
    [
        *entrypoints.WEB,
        entrypoints.WORKER,
        ("python", "-m", "app.workers"),
        ("python3.9", "-m", "app.worker"),
    ],
)
def test_only_whole_worker_vectors_are_visible(command):
    item = {"name": "worker", "command": list(command)}
    before = deepcopy(item)
    view = summarize_container_spec(item)
    assert view == item == before and view["command"] is not item["command"]
    item["args"] = [_MARK]
    assert summarize_container_spec(item) == {
        "name": "worker",
        "entrypoint_hidden": True,
        "has_command": True,
        "has_args": True,
    }
    assert summarize_container_spec({"name": "api", "command": list(command)})["entrypoint_hidden"]


@pytest.mark.parametrize("key", ["command", "args"])
@pytest.mark.parametrize("value", [_MARK, [_MARK], {"nested": _MARK}, [None], 0, False, [""], ""])
def test_malformed_or_unknown_vectors_mark_both_fields_unverified(key, value):
    container = {"name": "worker", "command": list(entrypoints.WORKER), key: value}
    before = deepcopy(container)
    row = summarize_container_spec(container)
    assert row["entrypoint_hidden"] and "command" not in row and "args" not in row
    assert container == before and _MARK not in repr(row)


def test_redis_fixed_config_path_requires_the_default_command():
    item = {"name": "redis", "args": ["redis-server", "/etc/redis-config/redis.conf"]}
    assert summarize_container_spec(item) == item
    marked = summarize_container_spec({**item, "command": [_MARK]})
    assert marked["entrypoint_hidden"] and "args" not in marked and "command" not in marked
    assert sop_steps.workload_spec_facts({"name": "redis", "containers": [marked]})["entrypoint_hidden"]
    assert summarize_container_spec({"name": "api"}) == {"name": "api"}


@pytest.mark.parametrize("reason", ["RunContainerError", "CreateContainerError", "StartError"])
def test_missing_executable_is_only_visible_with_a_complete_waiting_message(reason):
    def visible(message, name="worker", why=reason):
        return entrypoints.waiting(name, {"message": message, "reason": why})

    assert visible(EXEC) == visible("failed to create containerd task: " + EXEC) == EXEC
    assert visible(EXEC, "api") == visible(EXEC, why="CrashLoopBackOff") == HIDDEN
    for piece in ("\n", _MARK, " " * 300 + _MARK):
        assert visible(piece + EXEC) == visible(EXEC + piece) == HIDDEN
    assert visible(EXEC.replace("python3.11", "python3.11" + _MARK)) == HIDDEN
    assert visible(None) == "" and visible({"text": _MARK}) == HIDDEN


@pytest.mark.parametrize("field, value", [("args", [_MARK]), ("entrypoint_hidden", True)])
def test_timing_rechecks_even_if_the_caller_supplies_an_unsanitized_command(field, value):
    row = build("delay").get_workload("deployment", "worker")
    assert worker_timing._setting(row, NS, 7500)
    row["containers"][0][field] = value
    assert worker_timing._setting(row, NS, 7500) is None
