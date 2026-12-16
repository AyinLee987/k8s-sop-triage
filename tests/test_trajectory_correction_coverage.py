"""Only fixed, in-memory Holmes fixtures. Never open the original grading set."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_dispatch_comparison import _mixed

from scripts import correction_coverage as c


def test_one_observation_per_issued_request_even_with_two_warning_times():
    raw = _mixed()
    before = deepcopy(raw)
    row = c.freeze(raw)
    assert before == raw
    assert row["requests"] == 6 and row["fields"] == [] and row["syntax"] is None
    assert [(s["issued"], s["call"]) for s in row["calls"] if s["draft"]] == [(5, 2), (6, 1)]
    out = c.summarize({"a": row}, {"a": {"passed": False}})
    assert out["calls"] == {"before": 5, "after": 3, "both": 3, "either": 5, "drafts": 2}
    assert out["coverage"]["either_draft"] == {"runs": 1, "passed": 0, "failed": 1}
    for marker in ("private-", "tool_call_id", "tool_call_metadata", "filter_pattern", ".items"):
        assert marker not in json.dumps(row)


def test_only_actual_drafts_count_and_only_the_pending_prefix_is_visible(monkeypatch):
    def held(history, *, static_checks):
        assert static_checks and history[-1]["role"] == "assistant"
        assert sum(m["role"] == "assistant" for m in history) == 2
        return c.dispatch_draft.Draft("held")

    monkeypatch.setattr(c.dispatch_draft, "prepare", held)
    item = c.freeze(_mixed())
    assert c._groups(item)["warnings_only"]
    assert not c._groups(item)["tool_draft"]


@pytest.mark.parametrize("positions", [(), (1,), (2,), (2, 3, 3), (2, 3, 4)])
def test_candidate_positions_must_cover_exactly_expected_siblings(monkeypatch, positions):
    monkeypatch.setattr(
        c.dispatch_draft, "prepare", lambda *a, **kw: c.dispatch_draft.Draft("ready", positions)
    )
    with pytest.raises(ValueError):
        c.freeze(_mixed())


def test_separate_field_and_run_denominators_without_counting_format_as_an_edit():
    base = c.freeze(_mixed())
    fields = [
        {"field": "root_causes.0.evidence.3", "code": "currency_timing"},
        {"field": "root_causes.0.evidence.5", "code": "currency_timing"},
    ]
    plain = {**base, "calls": []}
    rows = {
        "a": {**base, "fields": fields},
        "b": {**plain, "syntax": {"ambiguous": True, "trailing_markers": False}},
        "c": plain,
        "d": {**plain, "fields": fields},
    }
    labels = {name: {"passed": name in {"a", "c"}} for name in rows}
    out = c.summarize(rows, labels)
    counts = out["coverage"]
    assert out["fields"] == 4
    assert counts["both_drafts"]["runs"] == 1 and counts["report_draft"]["runs"] == 2
    assert counts["either_draft"] == {"runs": 2, "passed": 1, "failed": 1}
    assert counts["with_syntax"] == {"runs": 3, "passed": 1, "failed": 2}
    assert counts["no_signal"]["runs"] == 1
    for bad in ({"a": {"passed": False}}, labels | {"b": {"passed": 1}}):
        with pytest.raises(ValueError):
            c.summarize(rows, bad)


def test_join_labels_after_freezing_all_runs_from_the_exact_bytes(tmp_path, monkeypatch):
    data = json.dumps(_mixed()).encode()
    files = [tmp_path / name for name in ("FL01-r1.json", "FL01-r2.json")]
    for i, f in enumerate(files):
        f.write_bytes(data + b" " * i)
    names = tuple(f.name for f in files)
    monkeypatch.setattr(c.trajectory_cost, "FILES", names)
    monkeypatch.setattr(c.trajectory_cost, "sources", lambda _: files)
    count = []
    original = c.freeze

    def freeze(raw):
        count.append(original(raw))
        return count[-1]

    monkeypatch.setattr(c, "freeze", freeze)

    def labels(rows, digests, *, verify_snapshot):
        assert verify_snapshot and len(count) == 2 and list(rows.values()) == count
        assert all("passed" not in row for row in count)
        assert digests == {f.name: sha256(f.read_bytes()).hexdigest() for f in files}
        return {n: {"passed": i == 0} for i, n in enumerate(names)}, {}

    monkeypatch.setattr(c.review_queue_audit, "checked_grades", labels)
    result = c.collect()
    assert result["coverage"]["all"] == {"runs": 2, "passed": 1, "failed": 1}
    assert "FL01-r1" in c.render(result)
    assert "共 12 次" in c.render(result)
    files.reverse()
    with pytest.raises(ValueError):
        c.collect()
