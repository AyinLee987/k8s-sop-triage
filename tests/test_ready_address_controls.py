"""The unit of a list entry is an address occurrence, not an endpoint."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_evidence import MEMBERS, ONE, _pair

from scripts import ready_address_controls as controls
from triage import endpoint_evidence as evidence


def _reported(rows, expr):
    params, body = _pair(rows, expr=expr)
    before = deepcopy((params, body))
    default = evidence.summarize(params, body)
    result = evidence.summarize(params, body, address_states=True)
    assert before == (params, body)
    if result is not None:
        assert {k: v for k, v in result.items() if k not in controls._PARTS} == default
        assert sum(result[k] for k in controls._PARTS) == result["address_entries"]
    return result


def test_one_member_can_supply_several_address_entries_or_none():
    summary = _reported(
        [
            {
                "e": [
                    {"a": ["x", "y"], "r": True},
                    {"a": ["z"], "r": False},
                    {"a": ["z"], "r": None},
                    {"a": [], "r": True},
                ],
                "p": [],
            }
        ],
        MEMBERS,
    )
    assert tuple(summary[k] for k in controls._PARTS) == (2, 1, 1, 0)
    assert (summary["ready_true"], summary["ready_addressed"]) == (2, 1)


@pytest.mark.parametrize("flags", [[True, False], [True], [True, False, True]])
def test_never_zip_flat_addresses_with_a_separate_list_even_if_lengths_match(flags):
    rows = [{"ready": ["a", "b"], "flags": flags}]
    out = _reported(rows, controls._QUERIES["separate"])
    assert tuple(out[k] for k in controls._PARTS) == (0, 0, 0, 2)


@pytest.mark.parametrize("falsey", [None, {}, {"other": False}])
def test_missing_status_cannot_be_read_as_false(falsey):
    out = _reported(
        [{"e": [{"a": ["x"], "r": falsey}], "p": []}], MEMBERS.replace(".conditions.ready", ".conditions")
    )
    assert tuple(out[k] for k in controls._PARTS) == (0, 0, 1, 0)


@pytest.mark.parametrize(
    "field,value",
    [("a", ["a", None]), ("a", "unknown"), ("a", {}), ("a", None), ("r", "true"), ("r", 0), ("r", 1)],
)
def test_invalid_values_cannot_supply_a_complete_partition(field, value):
    row = deepcopy(ONE)
    row["e"][0][field] = value
    assert _reported([row], MEMBERS) is None


def test_duplicate_readiness_sources_can_veto_but_never_establish_a_binding():
    expr = MEMBERS.replace("{e:", "{flags:[.endpoints[]?.conditions.ready],e:")
    assert _reported([{**ONE, "flags": [False]}], expr) is None
    row = {"e": [{"a": ["x"]}], "p": [], "flags": [True]}
    out = _reported([row], expr.replace(",r:.conditions.ready", ""))
    assert out["addresses_unknown"] == 1 and not out["addresses_ready"]


def _jq(expr, content):
    doc = json.loads(content)
    code = next(k for k, v in controls._QUERIES.items() if expr == v)
    if code == "error":
        return SimpleNamespace(
            returncode=5, stdout=b"", stderr=b'jq: error (at <stdin>:1): Cannot index string with string "ip"\n'
        )
    rows = []
    for item in doc["items"]:
        members = [{"a": m["addresses"], "r": m["conditions"].get("ready")} for m in item["endpoints"]]
        if code == "members":
            rows.append({"members": members})
        else:
            row = {"ready": [a for m in members for a in m["a"]]}
            if code == "separate":
                row["flags"] = [m["r"] for m in members]
            rows.append(row)
    return SimpleNamespace(
        returncode=0, stdout="".join(json.dumps(r) + "\n" for r in rows).encode(), stderr=b""
    )


def test_control_matrix_checks_both_orderings_and_different_address_splits():
    result = controls.experiment(_jq)
    counts = result["counts"]
    assert counts["fixtures"] == counts["index_errors"] == counts["correct_partitions"] == 64
    assert counts["jq_calls"] == 256 and counts["flat_overstates_ready_addresses"] == 60
    assert (
        counts["pairs"] == counts["same_flat_and_flags"] == 32
        and counts["different_ready_address_counts"] == 12
    )
    assert tuple(counts[k] for k in controls._PARTS) == (96, 96, 192, 0)
    assert not any(t in json.dumps(result) for t in ("192.0.2.", "2001:db8", ".items", "jq_expr"))


def test_zero_or_one_cannot_stand_in_for_explicit_booleans():
    def corrupt(expr, content):
        result = _jq(expr, content)
        if expr == controls._QUERIES["members"]:
            result.stdout = result.stdout.replace(b"true", b"1")
        return result

    with pytest.raises(ValueError):
        controls.experiment(corrupt)
