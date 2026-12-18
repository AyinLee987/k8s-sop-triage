"""An opt-in check audits the stated evidence without treating later free responses as known."""

import pytest
from sop_redis_clear_replay import EXITS
from sop_redis_current_replay import COMPETING, OLD, WARNING
from sop_redis_current_replay import fixture as process
from sop_redis_file_replay import FILES, GOOD, WIRING, fixture
from sop_redis_file_review import PROPOSAL, observe, trial


@pytest.mark.parametrize("case", [*FILES, *WIRING, *GOOD, "after"])
@pytest.mark.parametrize("api", [False, True])
def test_verify_redis_files_for_the_exact_quoted_warning(case, api):
    result = trial(fixture(case, api), "submit")
    assert result["held"] == int(case in (*FILES, *WIRING))
    assert result["file"] == int(case == "after")
    assert result["unchanged"] == result["runtime"] == int(case in GOOD)


@pytest.mark.parametrize("case", [*OLD, *COMPETING])
def test_citing_a_probe_excluded_from_the_view_does_not_establish_a_runtime_change(case):
    result = trial(process(case), "direct")
    assert result["held"] and not result["runtime"]


@pytest.mark.parametrize("route", EXITS)
@pytest.mark.parametrize("case", ["after", "missing", "plain", "duplicate"])
def test_all_scripted_exits_keep_the_same_inputs_and_cost(route, case):
    row = trial(fixture(case, False), route)
    assert row["file"] == int(case == "after")
    assert row["held"] == int(case in ("missing", "duplicate"))
    assert row["unchanged"] == int(case == "plain")


@pytest.mark.parametrize(
    "changes",
    [
        {"object": {"kind": "StatefulSet", "name": "redis", "namespace": "another"}},
        {"object": {"kind": "ConfigMap", "name": "redis-config"}},
        {"object": {"kind": "StatefulSet", "name": "db"}},
        {"cause_category": "other"},
        {"evidence": []},
        {"evidence": ["some text " + WARNING]},
        {"evidence": [WARNING + " unknown"]},
    ],
)
def test_out_of_scope_proposals_are_not_rewritten(changes):
    c = fixture("missing", False)
    proposal = {**PROPOSAL, **changes}
    assert observe(c, "direct", True, proposal) == observe(c, "direct", False, proposal)


@pytest.mark.parametrize(
    "extra,skip",
    [
        ({"name": "get_events", "arguments": {}}, True),
        ({"name": "get_logs", "arguments": {"pod": "redis-0", "tail": 5}}, True),
        ({"name": "get_pod", "arguments": {"name": "redis-0"}}, True),
        ({"name": "get_events", "arguments": {"object_name": "redis"}}, False),
        ({"name": "get_configmap", "arguments": {"name": "redis-config"}}, False),
        ({"name": "get_pod", "arguments": {"name": "missing"}}, False),
    ],
)
def test_later_evidence_skips_check_only_on_successful_new_reads(extra, skip):
    c = fixture("duplicate", False)
    a = observe(c, "submit", False, extra=extra)
    b = observe(c, "submit", True, extra=extra)
    assert a[1:] == b[1:]
    assert (a[0] == b[0]) == skip
    assert ("redis_file_review" in b[0].notes) == (not skip)


def test_qualified_file_claim_does_not_turn_into_a_different_diagnosis():
    c = fixture("after", False)
    proposal = {**PROPOSAL, "cause": "检查 redis-config 中追加的 requirepass", "evidence": [WARNING]}
    assert observe(c, "direct", True, proposal) == observe(c, "direct", False, proposal)
