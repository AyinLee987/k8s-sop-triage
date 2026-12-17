"""Artificial batches. No archived trajectories or infrastructure are required."""

import itertools
import json
from copy import deepcopy
from dataclasses import replace

import pytest
import test_quote_probe_dispatch as harness
from test_quote_recovery_trial import controls

from experiments.business import cart_filter, quote_batch
from scripts import quote_batch_trial as trial
from triage import quote_batch_review, quote_inquiry

logs = harness.logs


def panels():
    sample = controls()[0]
    cycle = [3, 0, 2, 4, 5, 1, 7]
    result = []
    for size in (8, 8, 38):
        template = []
        for i in range(size):
            for line in sample[3]["lines"][12:16]:
                event = json.loads(line)
                event["http.req.id"] = f"example-{i + 1}"
                event["timestamp"] = cart_filter.pinned._at(1000 + len(template))
                template.append(json.dumps(event, sort_keys=True, separators=(",", ":")))
        for seq in ([3] * size, [3] * (size - 1) + [7], (cycle * 6)[:size]):
            result.append(
                {"lines": template.copy(), "observations": [deepcopy(sample[j]["observation"]) for j in seq]}
            )
    return result


def test_individual_and_bulk_are_identical_and_first_request_can_be_misleading(logs):
    groups = panels()
    before = deepcopy(groups)
    quote_batch._validate(groups)
    report = trial.measure(harness.boundary()[0], logs, groups)
    assert before == groups
    assert report["dispatches"] == {"frontend": 36, "probes": 207, "blocked": 9}
    stats = report["groups"]
    for info in stats.values():
        assert info["targets"] == 54 and info["uncited_if_first_only"] == 51
        assert info["other_receiver"] + info["terminal"] == 54
    assert stats["homogeneous"]["incorrect_if_copied"] == 0
    assert stats["one"]["incorrect_if_copied"] == stats["one"]["recovered"] == 3
    assert stats["mixed"] == {
        "targets": 54,
        "uncited_if_first_only": 51,
        "incorrect_if_copied": 44,
        "other_receiver": 15,
        "terminal": 39,
        "recovered": 7,
    }
    costs = report["costs"]
    assert [(c["cap"], c["calls"], c["first_covered"], c["covered"]) for c in costs] == [
        (1, 162, 9, 162),
        (8, 21, 72, 162),
        (16, 15, 96, 162),
        (64, 9, 162, 162),
    ]
    assert all(
        a["peak_bytes"] < b["peak_bytes"] and a["bytes"] > b["bytes"] for a, b in itertools.pairwise(costs)
    )
    for private in ("example-", "tap", "Unimplemented", "request error", "http.req.id"):
        assert private not in json.dumps(report)


@pytest.mark.parametrize(
    "fault", ["swap", "drop", "duplicate", "rename", "size", "code", "bool", "retime", "profile"]
)
def test_go_contract_checked_again_before_dispatch(fault):
    groups = panels()
    row = groups[-1]
    if fault == "swap":
        row["observations"].reverse()
    if fault == "drop":
        row["observations"].pop()
    if fault == "duplicate":
        row["observations"][4] = row["observations"][1]
    if fault == "rename":
        row["lines"][2] = row["lines"][2].replace("example-1", "example-2")
    if fault == "size":
        row["lines"].pop()
    if fault == "code":
        row["observations"][2]["dispatch_return"] = "OK"
    if fault == "bool":
        row["observations"][2]["tap"] = True
    if fault == "retime":
        row["lines"][0] = row["lines"][1]
    if fault == "profile":
        row["lines"][4] += " "
    with pytest.raises(ValueError):
        quote_batch._validate(groups)


def _batch():
    group = panels()[2]
    targets = tuple(quote_inquiry.Target(f"example-{n + 1}", 2 * n + 1, 2 * n + 2) for n in range(8))
    ids = [t.request for t in targets]
    observed = trial._reader(group)(ids)
    assert [row["request"] for row in observed["rows"]] == ids[::-1]
    return targets, observed


def test_aligned_with_requested_ids_even_if_all_responses_reversed():
    targets, res = _batch()
    before = deepcopy(res)
    notes = quote_batch_review.review(targets, res)
    assert "example-" not in repr(notes)
    assert before == res
    assert [n.error_line for n in notes] == list(range(1, 16, 2))
    assert [n.terminal for n in notes] == [
        "method_return",
        "unknown",
        "without_method",
        "method_to_dispatch",
        "after_inner_client",
        "unknown",
        "after_inner_client",
        "method_return",
    ]
    assert notes[1].registered == "paymentservice" and notes[5].registered == "recommendationservice"
    assert notes[6].events == ("method_return", "after_inner_client") and notes[6].recoveries == ("server",)
    assert quote_batch_review.review(targets[::-1], res) == notes[::-1]


@pytest.mark.parametrize(
    "change",
    [
        "extra",
        "mismatch",
        "duplicate",
        "wrong_method",
        "missing",
        "caller",
        "counter",
        "unbound",
        "attempt",
        "short",
        "bad_position",
        "overlap",
        "raw",
        "case",
    ],
)
def test_never_accept_part_of_an_unaligned_batch(change):
    targets, res = _batch()
    rows = res["rows"]
    if change == "extra":
        rows.append(rows[0])
    if change == "mismatch":
        rows[1]["request"] = "new"
    if change == "duplicate":
        rows[1] = rows[2]
    if change == "wrong_method":
        rows[1]["handled"] = 0
    if change == "missing":
        del rows[2]["tap"]
    if change == "caller":
        rows[1]["caller"] = "OK"
    if change == "counter":
        rows[2]["tap"] = True
    if change == "unbound":
        rows[4]["bound"] = False
    if change == "attempt":
        rows[4]["single"] = False
    if change == "short":
        rows.pop()
    if change == "bad_position":
        targets = (replace(targets[0], error_line=True), *targets[1:])
    if change == "overlap":
        targets = (targets[0], replace(targets[1], error_line=2), *targets[2:])
    if change == "raw":
        res["raw"] = "secret"
    if change == "case":
        rows[5]["case"] = "handler"
    assert quote_batch_review.review(targets, res) is None
