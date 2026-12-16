"""Keep the archive-only trial independent of local models and installed Holmes versions."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_query_visibility import PRIVATE
from test_table_columns import _service
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from scripts import coach_feedback_repro as replay
from triage import tool_evidence


class Result:
    def __init__(self, saved):
        self.saved = saved

    @classmethod
    def model_validate(cls, saved):
        return cls(deepcopy(saved))

    def to_client_dict(self):
        return self.saved

    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        saved = self.saved
        item = saved["result"]
        before = tool_evidence._ECHO + json.dumps(item["params"]) + tool_evidence._END
        header = {key: saved[key] for key in ("tool_name", "tool_call_id")}
        text = before + tool_evidence._META + json.dumps({**(extra_metadata or {}), **header}) + item["data"]
        return {
            "tool_call_id": saved["tool_call_id"],
            "name": saved["tool_name"],
            "role": "tool",
            "content": text,
        }


def _example():
    raw = _raw([_service(), query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    raw["tool_calls"].reverse()
    return raw


def test_fixed_message_trial_aligns_by_id_and_counts_only_actual_appearances():
    raw = _example()
    prior = deepcopy(raw)
    report = replay.audit(raw, Result)
    assert raw == prior and report["messages"] == 3
    assert [(r["call"], r["code"], r["appearances"]) for r in report["rows"]] == [
        (2, "jq_index", 2),
        (3, "columns", 2),
    ]
    assert all(0 < r["bytes"] < 500 for r in report["rows"])
    for private in (SECRET, PRIVATE, ".items", "_27", "tool_call_id", "namespace"):
        assert private not in json.dumps(report)


@pytest.mark.parametrize("damage", ["wrong_body", "missing", "unexpected", "changed_client", "extra_metadata"])
def test_no_partial_run_survives_failed_serialization_checks(damage, monkeypatch):
    raw = _example()
    if damage == "wrong_body":
        raw["tool_calls"][0]["result"]["data"] += " "
    if damage == "missing":
        monkeypatch.setattr(replay.feedback, "trial", lambda *_: None)
    if damage == "unexpected":
        monkeypatch.setattr(replay.feedback, "trial", lambda *_: {"content": SECRET})
    if damage == "changed_client":

        def changed(req, call):
            call.saved["result"]["error"] = PRIVATE

        monkeypatch.setattr(replay.feedback, "trial", changed)
    if damage == "extra_metadata":

        def with_extra(self, extra_metadata=None, supports_vision=True):
            return Result.to_llm_message(self, extra_metadata, supports_vision) | {"unexpected": True}

        class Extra(Result):
            to_llm_message = with_extra

    with pytest.raises(ValueError):
        replay.audit(raw, Extra if damage == "extra_metadata" else Result)


def test_cli_writes_only_the_verified_aggregate_and_safe_rows(tmp_path, monkeypatch):
    cohort = replay.trajectory_cost
    name = cohort.FILES[0]
    monkeypatch.setattr(cohort, "FILES", (name,))
    monkeypatch.setattr(cohort, "DEFAULT", tmp_path)
    monkeypatch.setattr(replay.upstream, "load", lambda _: SimpleNamespace(result_type=Result))
    (tmp_path / name).write_text(json.dumps(_example()), encoding="utf8")
    out = tmp_path / "report.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    assert replay.main(args) == 0
    prior = out.read_bytes()
    info = json.loads(prior)["summary"]
    assert info["runs"] == 1 and info["messages"] == 3 and info["unchanged"] == 1 and info["hints"] == 2
    assert info["carried_bytes"] == 2 * info["new_bytes"] and info["rejected_controls"] == 8
    with pytest.raises(SystemExit):
        replay.main(args)
    assert out.read_bytes() == prior


def test_cli_never_echoes_result_validation_details(tmp_path, monkeypatch, capsys):
    def stop(*args):
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(replay, "reproduce", stop)
    out = tmp_path / "report.json"
    with pytest.raises(SystemExit):
        replay.main(["--source", str(tmp_path), "--out", str(out)])
    capture = capsys.readouterr()
    assert PRIVATE not in capture.err and not capture.out and not out.exists()
