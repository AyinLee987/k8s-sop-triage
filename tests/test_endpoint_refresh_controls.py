"""Check all three policies without the optional Holmes or jq binaries."""

import json
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_dispatch_repro import _api, _out

from scripts import endpoint_refresh_controls as trial


def _jq(program, payload):
    assert program in {trial._FAILED, trial._REPAIRED, trial._GUARDED, *trial._OLD.values()}
    if program == trial._FAILED:
        return SimpleNamespace(
            returncode=5, stdout=b"", stderr=b"jq: error (at <stdin>:1): Cannot iterate over null (null)\n"
        )
    rows = []
    for s in json.loads(payload)["items"]:
        if s["metadata"]["labels"]["kubernetes.io/service-name"] != "demo-cart":
            continue
        row = {
            "s": s["metadata"]["name"],
            "e": [{"a": m["addresses"], "r": m["conditions"].get("ready")} for m in s["endpoints"]],
        }
        keys = ("name", "port") if program == trial._OLD["partial"] else ("name", "protocol", "port")
        if s.get("ports") is None:
            assert program in (trial._REPAIRED, trial._GUARDED)
            ports = None
        else:
            ports = [{k: p[k] for k in keys} for p in s["ports"]]
        if program == trial._REPAIRED:
            for member in row["e"]:
                member["p"] = ports
        else:
            row["p"] = ports
        rows.append(row)
    return _out(rows)


def test_controlled_transitions_have_both_false_differences_and_missed_changes():
    calls = Counter()

    def measure(expr, payload):
        calls[expr] += 1
        return _jq(expr, payload)

    result = trial.experiment(_api(), measure)
    assert result["model_calls"] == 0 and result["synthetic"] is True
    assert calls == Counter(
        {
            trial._FAILED: 108,
            trial._REPAIRED: 108,
            trial._FLAT: 108,
            trial._OLD["raw"]: 36,
            trial._OLD["partial"]: 36,
        }
    )
    assert result["dispatches"] == {"shared": 216, "repair": 108, "slice": 72, "refused_controls": 36}
    repaired, old, compact = (result["summary"][k] for k in ("repair", "reuse", "slice"))
    for item in (repaired, compact):
        assert item["reads"] == item["cases"] == 108
        assert (item["correct"], item["held"]) == (90, 18)
        assert item["wrong"] == item["unsupported"] == item["missed"] == 0
    assert compact["bytes"] < repaired["bytes"]
    assert compact["peak_bytes"] == repaired["peak_bytes"]
    assert old["reads"] == 36 and old["correct"] == 48 and old["held"] == 12
    assert old["wrong"] == 36 and old["missed_difference"] == old["false_difference"] == 18
    assert old["unsupported"] == old["missed"] == 6
    buckets = result["followup_utf8_bytes_by_members_per_slice"]
    savings = [v["repair"] - v["slice"] for v in buckets.values()]
    assert 0 < savings[0] < savings[1] < savings[2]
    assert sum(savings) == repaired["bytes"] - compact["bytes"]
    for private in ("demo-cart", "192.0", "jq_expr", "metadata", "synthetic-", "TCP", "UDP", "grpc", "$slice"):
        assert private not in json.dumps(result)


@pytest.mark.parametrize(
    "before,after,want,truth",
    [
        ("wrong", "ok", "different", "match"),
        ("ok", "transport", "match", "different"),
        ("ok", "unready", "match", "unknown"),
        ("unready", "ok", "unknown", "match"),
        ("wrong", "hidden", "different", "match"),
        ("none", "none", "unknown", "unknown"),
    ],
)
@pytest.mark.parametrize("source", ["raw", "partial", "same"])
def test_only_the_stale_arm_reuses_a_complete_earlier_observation(before, after, want, truth, source):
    result, blocked = trial._trial(_api(), _jq, earlier=before, current=after, size=1, source=source)
    assert blocked == (source == "same")
    assert result["slice"][0] == result["repair"][0] == truth
    assert result["reuse"] == (result["repair"] if source == "partial" else (want, 0))
    if blocked:
        assert result["slice"] == result["repair"]


@pytest.mark.parametrize(
    "damage", ["stderr", "empty", "other_slice", "duplicate", "swapped", "boolean", "order", "missing"]
)
def test_do_not_score_an_invalid_dispatch(damage):
    def bad(program, payload):
        process = _jq(program, payload)
        if program != trial._FLAT:
            return process
        rows = [json.loads(line) for line in process.stdout.splitlines()]
        if damage == "stderr":
            process.stderr = b"private"
            return process
        if damage == "empty":
            rows.clear()
        if damage == "other_slice":
            rows[0]["s"] = "demo-1"
        if damage == "duplicate":
            rows[1] = deepcopy(rows[0])
        if damage == "swapped":
            rows[0]["p"], rows[1]["p"] = rows[1]["p"], rows[0]["p"]
        if damage == "boolean":
            rows[0]["e"][0]["r"] = 1
        if damage == "order":
            rows[0]["p"].reverse()
        if damage == "missing":
            del rows[0]["p"][0]["protocol"]
        return _out(rows)

    with pytest.raises(ValueError):
        trial._trial(_api(), bad, earlier="ok", current="wrong", size=8, source="raw")


def test_unexpected_advice_cannot_be_run_as_a_program(monkeypatch):
    calls = []

    def measure(program, payload):
        calls.append(program)
        return _jq(program, payload)

    monkeypatch.setattr(
        trial.tool_coach, "advise", lambda messages: [SimpleNamespace(params={"jq_expr": "private"})]
    )
    with pytest.raises(ValueError):
        trial._trial(_api(), measure, earlier="ok", current="wrong", size=8, source="raw")
    assert calls == [trial._OLD["raw"], trial._FAILED]


def test_actual_preview_honors_duplicate_veto_and_keeps_null_distinct_from_empty():
    calls = Counter()

    def measure(program, payload):
        calls[program] += 1
        return _jq(program, payload)

    data = trial.experiment(_api(), measure, preview=True)
    assert data["version"] == 2 and data["guarded_preview"]
    assert data["boundaries"] == {
        "cases": 12,
        "requests": 36,
        "match": 8,
        "different": 1,
        "unknown": 3,
        "null": 6,
        "empty": 3,
        "listed": 3,
        "no_child": 4,
    }
    assert calls == Counter(
        {
            trial._FAILED: 120,
            trial._REPAIRED: 120,
            trial._GUARDED: 84,
            trial._FLAT: 36,
            trial._OLD["partial"]: 36,
            trial._OLD["raw"]: 36,
        }
    )
    assert data["dispatches"]["refused_controls"] == 36
    repair, changed = (data["summary"][k] for k in ("repair", "slice"))
    assert changed["bytes"] < repair["bytes"]
    assert {**changed, "bytes": repair["bytes"]} == repair
    assert changed["correct"] == 90 and changed["held"] == 18
    for private in ("demo-cart", "192.0", "jq_expr", "metadata", "synthetic-", "TCP", "UDP", "grpc", "$slice"):
        assert private not in json.dumps(data)


@pytest.mark.parametrize(
    "damage", ["hidden", "empty_to_null", "null_to_empty", "second", "same_number", "unfiltered"]
)
def test_empty_member_cannot_hide_a_corrupt_parent(damage):
    def alter(program, payload):
        process = _jq(program, payload)
        if program != trial._GUARDED:
            return process
        rows = [json.loads(line) for line in process.stdout.splitlines()]
        p = rows[1]["p"]
        if damage == "hidden":
            del rows[1]["p"]
        elif damage == "empty_to_null" and p == []:
            rows[1]["p"] = None
        elif damage == "null_to_empty" and p is None:
            rows[1]["p"] = []
        elif damage == "second" and p:
            rows[1]["p"] = rows[0]["p"]
        elif damage == "same_number" and p:
            p[1]["name"] = "grpc"
        elif damage == "unfiltered":
            rows.insert(1, {**rows[0], "s": "demo-1"})
        return _out(rows)

    with pytest.raises(ValueError):
        trial._boundaries(_api(), alter)


@pytest.mark.parametrize("source", ["same", "raw", "partial"])
def test_wrong_preview_never_reaches_either_backend(monkeypatch, source):
    calls = []

    def measure(program, payload):
        calls.append(program)
        return _jq(program, payload)

    monkeypatch.setattr(
        trial.endpoint_slice_preview,
        "at_decision",
        lambda _: (
            SimpleNamespace(
                params={"jq_expr": "invalid"},
                summary={
                    "decision": "preview",
                    "issued": 2,
                    "first_check": "check_missing" if source == "partial" else "inspect_fields",
                },
            ),
        ),
    )
    with pytest.raises(ValueError):
        trial._trial(_api(), measure, earlier="ok", current="wrong", size=1, source=source, preview=True)
    assert calls == [trial._OLD[source], trial._FAILED]
