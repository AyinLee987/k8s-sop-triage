"""Compare decisions on the original synthetic transcript with every independent replay."""

import json
from collections import Counter
from itertools import chain, combinations

import pytest
from test_endpoint_feedback import Call
from test_tool_followup_log import example
from test_tool_intervention import _CASES, _edited, _jq, _log_reply, _runtime

from scripts import tool_intervention as intervention
from scripts import tool_recovery as recovery
from triage import tool_followup

_SHIFTED = {"log_recovered": [[1, 2]], "both_recovered": [[1]]}
_DIFFERENT = intervention._PAGE.replace("quantity=1", "quantity=2")


@pytest.fixture
def dispatch(monkeypatch):
    """Install the two synthetic backends without a dispatcher checkout, external jq or model."""
    original = Call.to_llm_message

    def with_failure(self):
        reply = original(self)
        if self.result.error:
            reply["content"] += self.result.error + ":\n\n"
        return reply

    def send_log(api, request, history):
        reply, client = _log_reply(api, request, history)
        result = client["result"]
        if result["status"] == "success":
            assert result["data"] == intervention._PAGE and reply["content"].endswith(result["data"])
            reply["content"] = reply["content"].removesuffix(result["data"]) + api.page
            result["data"] = api.page
        return reply, client

    monkeypatch.setattr(Call, "to_llm_message", with_failure)
    monkeypatch.setattr(intervention, "_send_log", send_log)

    def run(turns, shifted=False):
        api = _runtime()

        def log_at(number):
            api.page = _DIFFERENT if shifted and number == 3 else intervention._PAGE
            return api, api.page

        return intervention._execute(api, _jq, turns, log_at=log_at)

    return run


def _errors(turns):
    return [n for n, action in enumerate(chain.from_iterable(turns), 1) if action.endswith("_error")]


def _expected(turns, edits, shifted):
    """Independent evidence clocks. A duplicate is refused and cannot replace a prior success."""
    seen, blocked, visible = set(), [], {}
    number = 0
    for turn, group in enumerate(_edited(turns, edits), 1):
        for action in group:
            number += 1
            if action in seen:
                blocked.append(number)
            elif action == "query_ok" or (action == "log_ok" and not (shifted and number == 3)):
                visible[action] = turn + 1
        seen.update(group)
    complete = len(visible) == 2
    return {
        "complete": complete,
        "complete_from": max(visible.values()) if complete else None,
        "blocked": blocked,
    }


def _predictions(name):
    turns, first, _ = _CASES[name]
    faults = _errors(turns)
    # Identify the scripted parameter matches independently of the replay outcome.
    remaining = {"log_recovered": [2], "query_recovered": [1], "both_recovered": []}
    return {"first": first, "all": faults, "unmatched": remaining.get(name, faults)}


@pytest.mark.parametrize("name", list(_CASES))
def test_choices_on_original_records_keep_parallel_ties_and_skip_only_exact_recoveries(dispatch, name):
    raw, _ = dispatch(_CASES[name][0])
    assert recovery._choose(raw) == _predictions(name)


@pytest.mark.parametrize("name", list(_SHIFTED))
def test_exact_retry_is_not_proof_that_the_expected_log_line_was_recovered(dispatch, name):
    turns = _CASES[name][0]
    stable, original = dispatch(turns)
    shifted, changed = dispatch(turns, shifted=True)
    assert json.dumps(stable).replace("quantity=1", "quantity=2") == json.dumps(shifted)
    assert original["log"] is True and changed["log"] is False
    assert original["query"] == changed["query"]
    links = tool_followup.audit(stable)
    assert links == tool_followup.audit(shifted)
    log = links["rows"][0]
    assert log["code"] == "log_unquoted" and log["status"] == "exact"
    assert [item["call"] for item in log["followups"]] == [3]
    assert recovery._choose(stable) == recovery._choose(shifted) == _predictions(name)


def test_every_strategy_is_chosen_only_from_the_original_and_scored_on_its_own_replay(dispatch, monkeypatch):
    chosen, observed = Counter(), Counter()
    snapshots = []
    choose = recovery._choose

    def track(record):
        snapshots.append(observed.total())
        chosen[json.dumps(record, sort_keys=True)] += 1
        return choose(record)

    def run(turns, shifted):
        observed[shifted, turns] += 1
        return dispatch(turns, shifted=shifted)

    monkeypatch.setattr(recovery, "_choose", track)
    report = recovery.experiment(lambda turns: run(turns, False), lambda turns: run(turns, True))
    expected_records, branches = Counter(), Counter()
    for group, names in (("stable", _CASES), ("shifted", _SHIFTED)):
        shifted = group == "shifted"
        cases = report[group]["cases"]
        assert cases.keys() == names.keys()
        for name, case in cases.items():
            turns, _, stable_minimum = _CASES[name]
            raw, _ = dispatch(turns, shifted=shifted)
            expected_records[json.dumps(raw, sort_keys=True)] += 1
            faults = _errors(turns)
            assert case["trials"] == 2 ** len(faults)
            assert case["original_complete"] is _expected(turns, [], shifted)["complete"]
            for size in range(len(faults) + 1):
                for edits in combinations(faults, size):
                    branches[shifted, _edited(turns, edits)] += 1
            minimum = _SHIFTED[name] if shifted else stable_minimum
            assert case["minimal_edits"] == minimum
            predictions = _predictions(name)
            assert case["choices"].keys() == predictions.keys()
            for method, edits in predictions.items():
                result = case["choices"][method]
                assert result["edits"] == edits
                assert result["minimal"] is (edits in minimum)
                expected = _expected(turns, edits, shifted)
                assert result["complete"] is expected["complete"]
                assert result["complete_from"] == expected["complete_from"]
                assert result["blocked"] == expected["blocked"]
    assert chosen == expected_records
    assert observed == branches and observed.total() == 29 + 8
    # Each call to choose intervenes immediately after one unedited replay.
    # No alternative in that case has run yet, even when the original already succeeds.
    expected_start = 1
    for group in ("stable", "shifted"):
        for case in report[group]["cases"].values():
            assert snapshots.pop(0) == expected_start
            expected_start += case["trials"]
    assert not snapshots
    public = json.dumps(report, allow_nan=False)
    for token in ("quantity=", "frontend-synthetic", "192.0.2.", "2001:db8", ".items", "synthetic-", "jq_expr"):
        assert token not in public


def test_distinguish_minimal_repairs_from_successes_and_blocked_repeats(dispatch):
    report = recovery.experiment(dispatch, lambda turns: dispatch(turns, shifted=True))
    assert report["synthetic"] is True and report["model_calls"] == 0
    assert report["stable"]["summary"] == {
        "cases": 9,
        "trials": 29,
        "incomplete": 7,
        "first": {"edits": 9, "complete": 6, "recovered": 4, "minimal": 5, "blocked": 2},
        "all": {"edits": 14, "complete": 9, "recovered": 7, "minimal": 6, "blocked": 4},
        "unmatched": {"edits": 10, "complete": 9, "recovered": 7, "minimal": 9, "blocked": 0},
    }
    assert report["shifted"]["summary"] == {
        "cases": 2,
        "trials": 8,
        "incomplete": 2,
        "first": {"edits": 2, "complete": 1, "recovered": 1, "minimal": 1, "blocked": 2},
        "all": {"edits": 4, "complete": 2, "recovered": 2, "minimal": 1, "blocked": 3},
        "unmatched": {"edits": 1, "complete": 0, "recovered": 0, "minimal": 0, "blocked": 0},
    }


def test_silent_predictors_cannot_remove_successful_branches_or_define_the_minimum(dispatch, monkeypatch):
    monkeypatch.setattr(recovery, "_choose", lambda _: {"first": [], "all": [], "unmatched": []})
    report = recovery.experiment(dispatch, lambda turns: dispatch(turns, shifted=True))
    for group in ("stable", "shifted"):
        for name, case in report[group]["cases"].items():
            expected = _CASES[name][2] if group == "stable" else _SHIFTED[name]
            assert case["minimal_edits"] == expected
            for choice in case["choices"].values():
                assert choice["edits"] == [] and choice["blocked"] == []
                assert choice["complete"] is case["original_complete"]


def test_changed_controls_are_still_unmatched_and_missing_history_is_not_a_clean_run():
    changed = example({"limit": 60})
    assert tool_followup.audit(changed)["rows"][0]["status"] == "changed"
    assert recovery._choose(changed) == {"first": [1], "all": [1], "unmatched": [1]}
    changed["messages"].pop(3)
    with pytest.raises(ValueError):
        recovery._choose(changed)


def test_cli_creates_only_a_complete_result_and_does_not_echo_upstream_errors(tmp_path, monkeypatch, capsys):
    marker = "private-trial-response"
    out = tmp_path / "study.json"
    args = ["--source", marker, "--jq", marker, "--out", str(out)]

    def unavailable(*_):
        raise RuntimeError(marker)

    monkeypatch.setattr(recovery, "reproduce", unavailable)
    with pytest.raises(SystemExit) as exc:
        recovery.main(args)
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and marker not in captured.err

    report = {name: {"summary": {"trials": n}} for name, n in (("stable", 29), ("shifted", 8))}
    monkeypatch.setattr(recovery, "reproduce", lambda *_: report)
    assert recovery.main(args) == 0 and json.loads(out.read_bytes()) == report
    assert json.loads(capsys.readouterr().out) == {"stable": {"trials": 29}, "shifted": {"trials": 8}}
    monkeypatch.setattr(recovery, "reproduce", lambda *_: pytest.fail("must stop before running tools"))
    with pytest.raises(SystemExit):
        recovery.main(args)
    assert json.loads(out.read_bytes()) == report


def test_formatter_mismatch_stops_before_query_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery.pinned, "_load", lambda _: None)
    monkeypatch.setattr(recovery, "_page", lambda _, line: line)
    monkeypatch.setattr(intervention, "_backend", lambda *_: pytest.fail("no dispatcher before page checks"))
    with pytest.raises(ValueError):
        recovery.reproduce(tmp_path, tmp_path / "jq")
