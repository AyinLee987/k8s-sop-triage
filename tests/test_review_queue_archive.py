"""Synthetic blind keys in a different order from their three repeated source files."""

import json

import pytest
from test_coach_coverage_archive import archive  # noqa: F401

from scripts import review_queue_audit as audit


@pytest.fixture
def costs(archive, monkeypatch):  # noqa: F811
    # The three synthetic records have 1, 3 and 2 calls. A, B and C are repeats 2, 3 and 1.
    usage = {"FL02-A": 30, "FL02-B": 20, "FL02-C": 10}
    batch = audit.compare_grades.CheckedBatch(None, {k: {} for k in usage}, usage, None)
    monkeypatch.setattr(audit.compare_grades, "checked_batches", lambda _: {"batch": batch})
    monkeypatch.setattr(
        audit.trajectory_cost, "audit", lambda raw: ({"total_tokens": 10 * len(raw["tool_calls"])}, [])
    )
    return usage


def test_finish_all_decisions_and_source_usage_before_opening_labels(costs, monkeypatch, capsys):
    seen = []
    screen, usage, loader = audit.review_queue.freeze, audit.trajectory_cost.audit, audit.compare_grades.load

    def freeze(raw):
        seen.append(("freeze", len(raw["tool_calls"])))
        return screen(raw)

    def measure(raw):
        seen.append(("usage", len(raw["tool_calls"])))
        return usage(raw)

    def load(path):
        assert seen == [(name, k) for k in (1, 3, 2) for name in ("freeze", "usage")]
        return loader(path)

    monkeypatch.setattr(audit.review_queue, "freeze", freeze)
    monkeypatch.setattr(audit.trajectory_cost, "audit", measure)
    monkeypatch.setattr(audit.compare_grades, "load", load)
    audit.main([])
    text = capsys.readouterr().out
    assert not any(x in text for x in ("private", "FL02", "hint_count", "tool_call_id", "answer_file"))
    report = json.loads(text)
    assert report["usage_checked"] == report["source_digests_checked"] == 3
    assert report["priority"]["failed_tokens"] == 30
    assert report["priority"]["passed_tokens"] == 20
    assert report["rest"]["passed_tokens"] == 10


@pytest.mark.parametrize("bad", [29, 10, 30.0, False, None])
def test_cost_is_cross_checked_by_the_repeat_in_the_key(costs, bad):
    costs["FL02-A"] = bad
    with pytest.raises(ValueError):
        audit.collect()


def test_byte_drift_is_fatal_even_with_the_same_parsed_answer(costs, tmp_path):
    with (tmp_path / "FL02-r2.json").open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError):
        audit.collect()


def test_absent_digest_is_counted_as_unverified(costs, tmp_path):
    path = tmp_path / "blind_key.json"
    key = json.loads(path.read_bytes())
    del key["FL02-B"]["answer_sha256"]
    path.write_text(json.dumps(key), encoding="utf8")
    assert audit.collect()["source_digests_checked"] == 2


def test_reordered_inventory_is_rejected_before_grading(costs, monkeypatch, tmp_path):
    monkeypatch.setattr(
        audit.trajectory_cost,
        "sources",
        lambda _: [tmp_path / n for n in reversed(audit.trajectory_cost.FILES)],
    )
    monkeypatch.setattr(audit.compare_grades, "load", lambda _: pytest.fail("premature label access"))
    with pytest.raises(ValueError):
        audit.collect()


def test_cli_withholds_private_errors(monkeypatch, capsys):
    def broken():
        raise ValueError("private input")

    monkeypatch.setattr(audit, "collect", broken)
    with pytest.raises(SystemExit):
        audit.main([])
    streams = capsys.readouterr()
    assert not streams.out and "private input" not in streams.err
