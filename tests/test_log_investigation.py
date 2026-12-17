"""No grade, archive or raw line may be needed by a page-ranking policy."""

import json
from fractions import Fraction

import pytest
from test_log_funnel import page
from test_log_handoff_pages import record

from scripts import log_investigation_replay as replay
from triage import log_investigation as live
from triage import log_preview


def test_small_page_and_later_first_view_both_remove_apparent_novelty():
    inputs = ["error x\nlog a\nok", "error x", "log b\nlog a"]
    entries = live.candidates(inputs, 1, byte_cap=4096)
    first, second = entries
    assert first.index == 0 and second.index == 2
    assert first.new_shapes == first.important_shapes == 0
    assert second.new_shapes == 1 and live.preferred(entries) == (second,)
    assert "error x" not in repr(first)
    assert second.page.extract(inputs[second.index]) == "log b"


def test_important_families_then_other_shapes_and_preserve_all_ties():
    a = '{"severity":"error","message":"read 42"}'
    b = '{"severity":"error","message":"read 83"}'
    groups = live.candidates(
        [a + "\n" + b + "\nok", "message one\nmessage two\nok", "warning\nok"], 1, byte_cap=4096
    )
    assert groups[0].new_shapes == groups[0].important_shapes == 1
    assert groups[1].new_shapes == 2 and groups[1].important_shapes == 0
    assert live.preferred(groups) == (groups[0], groups[2])


def test_deep_local_content_can_be_consulted_but_labels_never_decide_selection(monkeypatch):
    def deny(*a, **kw):
        raise AssertionError("a scoring rule ran during ranking")

    monkeypatch.setattr(log_preview, "log_signals", deny)
    inputs = ["error\ninfo", "log\ninfo"]
    choices, _ = replay._freeze(inputs, [s.splitlines() for s in inputs], 1)
    assert choices["shapes"] == (0,)


@pytest.mark.parametrize(
    "inputs,n,cap",
    [
        (["bad\n\nrow"], 10, 200),
        (["bad\n\nrow"], 1, 200),
        ([" "], 3, 200),
        ([None], 2, 2),
        (["x"], True, 200),
        (["x"], 0, 200),
        (["x"], 3, None),
        (["x"], 3, False),
        ("wrong", 2, 2),
        ([log_preview.TRUNCATION_PREFIX], 2, 100),
    ],
)
def test_bad_inputs_are_not_silently_kept_as_short_pages(inputs, n, cap):
    with pytest.raises(ValueError):
        live.candidates(inputs, n, byte_cap=cap)


def test_empty_view_has_no_cost_and_unavailable_marker_is_kept_in_the_denominator():
    values = ["collector busy" + "x" * 4200 + "\nvisible"]
    assert not live.preferred(live.candidates(values, 1, byte_cap=4096))
    counts, methods = replay.evaluate(values, 1)
    assert counts["hidden"] == 1 and counts["best_one"] == counts["reachable"] == 0
    assert all(not m["hits"] and not m["bytes"] for m in methods.values())


def test_repeated_signal_type_is_counted_once_and_subtracted_across_the_whole_run():
    bodies = ["deadline exceeded\ncollector busy\nok", "deadline exceeded\nok", "collector busy"]
    counts, methods = replay.evaluate(bodies, 1)
    assert counts["initial"] == 1 and counts["hidden"] == counts["reachable"] == 1
    assert methods["random"]["types"] == methods["random"]["hits"] == 1
    assert counts["options"] == 2
    assert replay.evaluate(bodies[::-1], 1) == (counts, methods)


def test_best_single_view_is_not_the_union_and_fractional_ties_use_all_options():
    bodies = ["collector busy\nok", "i/o timeout\nok", "other\nok"]
    counts, methods = replay.evaluate(bodies, 1)
    assert counts["best_one"] == 1 and counts["reachable"] == 2
    assert methods["size"]["types"] == Fraction(2, 3)
    assert methods["random"]["hits"] == Fraction(2, 3)
    assert methods["random"]["bytes"] == Fraction(sum(len(s.splitlines()[0]) for s in bodies), 3)
    assert all(s["types"] <= counts["best_one"] for s in methods.values())


def test_different_marker_types_on_one_line_count_once_each_but_only_one_success():
    counts, methods = replay.evaluate(["collector busy and connection refused\nok"], 1)
    assert counts["hidden"] == 2 and counts["best_one"] == 2
    for result in methods.values():
        assert result["types"] == 2 and result["hits"] == 1


def test_no_excess_rows_is_valid_and_has_no_action():
    counts, scores = replay.evaluate(["ok", "deadline exceeded"], 6)
    assert counts["pages"] == 2 and counts["initial"] == 1 and counts["options"] == 0
    assert not any(r["actions"] for r in scores.values())


def test_numeric_aggregates_only_and_no_overwrite(tmp_path, monkeypatch):
    raw = record(("success", page(limit=30)))
    out = replay._totals([raw, raw])
    assert out["cohort"]["10"]["counts"]["options"] == 2
    text = json.dumps(out)
    for word in ("frontend", "message", "private", "sequence", "pod_name", "sha256", "tool_call"):
        assert word not in text
    dest = tmp_path / "experiment.json"
    monkeypatch.setattr(replay, "audit", lambda: out)
    replay.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes()) == out
    with pytest.raises(SystemExit):
        replay.main(["--out", str(dest)])


def test_all_policies_use_the_same_feasible_options_under_the_byte_cap():
    large = "\n".join(["x" * 4100] + ["ok"] * 10)
    small = "\n".join(["deadline exceeded"] + ["ok"] * 5)
    counts, scores = replay.evaluate([large, small], 5)
    assert counts["options"] == counts["blocked"] == 1
    assert all(r["actions"] == r["hits"] == 1 for r in scores.values())
    counts, scores = replay.evaluate([large], 5)
    assert counts["blocked"] == 1 and counts["options"] == 0
    assert all(r["actions"] == r["hits"] == 0 for r in scores.values())


@pytest.mark.parametrize("damage", ["bytes", "duplicate", "overlap", "first", "position", "budget", "length"])
def test_ranking_does_not_trust_option_counts_or_unchecked_indexes(monkeypatch, damage):
    from dataclasses import replace

    original = live.candidates

    def alter(bodies, n, *, byte_cap):
        (row,) = original(bodies, n, byte_cap=byte_cap)
        changes = {
            "bytes": {"indexes": (0,), "bytes": 0},
            "duplicate": {"indexes": (1, 1), "bytes": 3},
            "overlap": {"indexes": (11,), "bytes": 1},
            "first": {"first": (0,)},
            "position": {"indexes": (-1,), "bytes": 1},
            "budget": {"indexes": (0,), "bytes": 4500},
            "length": {"indexes": tuple(range(1, 11)), "bytes": 19},
        }
        return (replace(row, page=replace(row.page, **changes[damage])),)

    monkeypatch.setattr(live, "candidates", alter)
    with pytest.raises(ValueError):
        replay.evaluate(["\n".join(["x" * 4500] + ["a"] * 12)], 3)
