"""Exercise the fixed control boundaries without any subprocess or cluster access."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_endpoint_query import BAD_IP
from test_table_column_controls import _reply

from scripts import dispatch_draft_controls as study
from triage import dispatch_draft, tool_evidence

_PRINTER = Path(__file__).resolve().parents[1] / "experiments/tableprinter/printer.json"


@pytest.fixture
def groups():
    items = study.tables._load(_PRINTER)
    return [items[i : i + 3] for i in range(0, len(items), 3)]


def _reply_message(request, data):
    fn = request["function"]
    args = fn["arguments"]
    meta = {"tool_call_id": request["id"], "tool_name": fn["name"]}
    return {
        "role": "tool",
        "tool_call_id": request["id"],
        "name": fn["name"],
        "content": tool_evidence._ECHO
        + args
        + tool_evidence._END
        + tool_evidence._META
        + json.dumps(meta)
        + json.dumps(data),
    }


def test_copies_agree_with_independent_handwritten_arms_even_with_reversed_receipts(groups):
    for group in groups:
        first, pending = study._inputs(group, correct=False)
        table, address = first["tool_calls"]
        error = {
            "scope": {
                **study.addresses._SCOPE,
                "api_version": "discovery.k8s.io/v1",
                "resource": "endpointslices",
            },
            "matches_found": 0,
            "total_items_processed": 3,
            "results": [],
            "stderr": BAD_IP,
            "notes": [],
        }
        left, right = _reply_message(table, _reply(group[0])), _reply_message(address, error)
        expected = study._inputs(group, correct=True)[1]
        for replies in ([left, right], [right, left]):
            prefix = [first, *replies, pending]
            original = deepcopy(prefix)
            draft = dispatch_draft.prepare(prefix)
            service = group[0]["kind"] == "services"
            assert draft.positions == ((2, 3, 4) if service else (2, 3))
            assert draft.message == expected
            assert (expected["tool_calls"][3] == pending["tool_calls"][3]) == (not service)
            restricted = dispatch_draft.prepare(prefix, projections_only=True)
            kept = deepcopy(expected)
            kept["tool_calls"][2] = pending["tool_calls"][2]
            assert restricted.positions == ((2, 4) if service else (2,))
            assert restricted.message == kept
            assert prefix == original


@pytest.mark.parametrize("correct", [True, False])
@pytest.mark.parametrize("position", [0, 1, 3])
def test_modified_values_never_reach_any_query_runner(monkeypatch, groups, correct, position):
    def unexpected(*a, **k):
        pytest.fail("unrecognized input reached backend")

    monkeypatch.setattr(study.queries, "_reply", unexpected)
    monkeypatch.setattr(study.tables, "_reply", unexpected)
    monkeypatch.setattr(study.addresses, "_backend", unexpected)
    for group in groups:
        _, message = study._inputs(group, correct=correct)
        req = message["tool_calls"][position]
        params = study.queries._compact(json.loads(req["function"]["arguments"]))
        params["namespace"] = "unexpected"
        with pytest.raises(ValueError):
            study._data(None, None, unexpected, group, req["id"], params, correct=correct)


def _mock_study(monkeypatch, groups, mutate, *, compare_projections=False, disturb=None):
    def arm(*args, adopt, projections_only=False):
        fix_log = adopt and not projections_only
        group = args[-1]
        ok = adopt and group[0]["case"] == "service_complete"
        counts = {
            "requests": 6,
            "outer_success": 5 + int(fix_log),
            "query_errors": 3 - int(adopt),
            "query_reads": 5,
            "log_reads": int(fix_log),
            "addresses": 4 * int(adopt),
            "table_rows": 2,
            "table_target": int(ok),
        }
        shared = ({"name": "private-peer", "status": "ok"},)
        if adopt:
            mutate(counts, shared)
        outcome = study._Outcome(
            counts,
            shared,
            ({"status": "success" if fix_log else "error", "data": "private-log"},),
            ({"rows": int(adopt), "data": "private-rows"},),
        )
        if projections_only and disturb:
            disturb(outcome)
        return outcome

    monkeypatch.setattr(study, "_arm", arm)
    return study._study(
        None,
        None,
        None,
        None,
        [row for group in groups for row in group],
        compare_projections=compare_projections,
    )


def test_separate_dispatches_from_backend_reads_without_exporting_peer_content(monkeypatch, groups):
    result = _mock_study(monkeypatch, groups, lambda *_: None)
    assert "projections_only" not in result and "private-" not in json.dumps(result)
    left, right = result["original"], result["adopted"]
    assert result["pairs"] == 4
    assert left["requests"] == right["requests"] == 24
    assert left["query_reads"] == right["query_reads"] == 20
    assert (left["log_reads"], right["log_reads"]) == (0, 4)
    assert (left["table_target"], right["table_target"]) == (0, 1)


@pytest.mark.parametrize(
    "field", ["requests", "query_reads", "log_reads", "addresses", "table_target", "peer", "order"]
)
def test_any_drift_in_either_counts_or_unchanged_controls_aborts(monkeypatch, groups, field):
    def mutate(counts, shared):
        if field == "peer":
            shared[0]["status"] = "changed"
        elif field == "order":
            shared[0]["name"] = shared[0].pop("name")
        else:
            counts[field] += 1

    with pytest.raises(ValueError):
        _mock_study(monkeypatch, groups, mutate)


def test_bad_printer_input_cannot_launch_the_experiment_or_publish_a_report(monkeypatch, tmp_path, capsys):
    path = tmp_path / "private-file.json"
    path.write_bytes(_PRINTER.read_bytes() + b" ")
    out = tmp_path / "report.json"
    monkeypatch.setattr(study.tables.table, "_template", lambda *_: pytest.fail("must reject first"))
    with pytest.raises(SystemExit) as error:
        study.main(["--printer", str(path), "--jq", "unknown", "--source", "private-path", "--out", str(out)])
    captured = capsys.readouterr()
    assert error.value.code == 2 and not captured.out and "private" not in captured.err and not out.exists()


def test_third_arm_shares_each_outcome_with_the_corresponding_reference(monkeypatch, groups):
    result = _mock_study(monkeypatch, groups, lambda *_: None, compare_projections=True)
    assert "private-" not in json.dumps(result)
    restricted = result["projections_only"]
    assert restricted == {**result["adopted"], "log_reads": 0, "outer_success": 20}
    assert restricted["query_reads"] == result["original"]["query_reads"] == 20


@pytest.mark.parametrize("field", ["shared", "log", "projections", "log_reads", "outer_success", "addresses"])
def test_restricted_comparison_rejects_equal_totals_with_different_content_and_count_drift(
    monkeypatch, groups, field
):
    def disturb(outcome):
        if field in outcome.stats:
            outcome.stats[field] += 1
        else:
            getattr(outcome, field)[0]["data"] = "changed"
        assert "private-" not in repr(outcome)

    with pytest.raises(ValueError):
        _mock_study(monkeypatch, groups, lambda *_: None, compare_projections=True, disturb=disturb)
