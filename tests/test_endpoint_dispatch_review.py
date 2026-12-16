"""A later reply can challenge a prediction, never determine eligibility."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import FIRST, SECOND, _bad
from test_endpoint_query import BAD_IP, query
from test_endpoint_retry import FINAL, _record
from test_query_visibility import PRIVATE
from test_trajectory_cost import SECRET

from scripts import endpoint_dispatch_review as audit


@pytest.mark.parametrize("outcome", ["original_error", "empty", "nonempty", "other_error", "different_version"])
def test_current_outcome_not_used_to_choose_a_fix(outcome):
    current = {
        "original_error": _bad(SECOND),
        "empty": query(SECOND),
        "nonempty": query(SECOND, [{"peers": [PRIVATE]}]),
        "other_error": query(SECOND, err=BAD_IP.replace('"ip"', '"id"')),
        "different_version": _bad(SECOND, version="v1"),
    }[outcome]
    record = _record([_bad()], [current], [query(FINAL)])
    before = deepcopy(record)
    result = audit.audit(record)
    assert record == before
    assert result["dispatch"][1] == {
        "call": 2,
        "turn": 2,
        "status": "offer",
        "reason": "drop_ip",
        "controls": [1],
    }
    correct = outcome == "original_error"
    assert result["original_outcomes"] == [
        {"call": 2, "visible_from": 3, "original_address_error": correct, "same_as_later_edit": correct}
    ]
    assert result["counts"] == {
        "jq_requests": 3,
        "slice_requests": 3,
        "offer": 1,
        "hold": 1,
        "review": 1,
        "original_address_errors": int(correct),
        "same_as_later_edit": int(correct),
    }
    for value in (FIRST, SECOND, "jq_expr", PRIVATE, SECRET, "Cannot index", "addresses[]", ".items"):
        assert value not in json.dumps(result)


def test_allied_or_unrelated_parallel_requests_do_not_become_earlier_evidence():
    report = audit.audit(_record([_bad(), _bad(SECOND), query(FIRST, kind="services")]))
    assert report["counts"] == {"jq_requests": 3, "slice_requests": 2, "hold": 2}
    assert not report["original_outcomes"]


def test_an_invalid_call_map_fails_without_output_or_source_text(tmp_path, monkeypatch, capsys):
    record = _record([_bad()], [_bad(SECOND)])
    record["tool_calls"].append(deepcopy(record["tool_calls"][0]))
    monkeypatch.setattr(audit, "reproduce", lambda: audit.audit(record))
    out = tmp_path / "local.json"
    with pytest.raises(SystemExit) as error:
        audit.main(["--out", str(out)])
    assert error.value.code == 2
    assert not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and captured.err == "Cannot verify the complete cohort or write the report.\n"


def test_never_overwrite_a_previous_experiment(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(audit, "reproduce", lambda: {"counts": {"offer": 0}})
    out = tmp_path / "local.json"
    assert audit.main(["--out", str(out)]) == 0
    before = out.read_bytes()
    monkeypatch.setattr(audit, "reproduce", lambda: pytest.fail("should not read archive"))
    with pytest.raises(SystemExit):
        audit.main(["--out", str(out)])
    assert before == out.read_bytes()
    assert json.loads(capsys.readouterr().out) == {"offer": 0}


@pytest.mark.parametrize("change", ["compaction", "turns", "record_only", "archive"])
def test_unreliable_historical_record_cannot_be_counted(change):
    record = _record([_bad()], [_bad(SECOND)])
    if change == "compaction":
        record["num_compactions"] = 1
    elif change == "turns":
        record["num_llm_calls"] = 99
    elif change == "record_only":
        record["record_only"] = True
    else:
        record["tool_calls"][0]["tool_name"] = "kubernetes_count"
    with pytest.raises(ValueError):
        audit.audit(record)


def test_dispatch_and_post_hoc_confirmation_reject_the_same_spliced_diagnostic():
    false = query(SECOND, err=BAD_IP.replace('"ip"', '"id" with string "ip"'))
    before = audit.audit(_record([false], [_bad()]))
    assert before["dispatch"][-1]["status"] != "offer"
    after = audit.audit(_record([_bad()], [false]))
    assert after["dispatch"][-1]["status"] == "offer"
    assert after["counts"]["original_address_errors"] == after["counts"]["same_as_later_edit"] == 0


def test_spliced_null_diagnostic_is_not_a_confirmed_port_recurrence():
    from test_endpoint_retry import GUARDED
    from test_query_comparison import ITERATE

    from triage import endpoint_query

    splice = ITERATE.replace("over null", "over null in another field. Cannot iterate over null")
    with pytest.raises(ValueError):
        endpoint_query._check(endpoint_query._projection(GUARDED), {"stderr": splice}, "jq_iterate")
