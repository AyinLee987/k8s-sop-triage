"""Synthetic controls for the evidence available to each blind reader."""

import re
from collections import Counter
from copy import deepcopy

import pytest
from test_route_witness_repro import _summary

from experiments.log_sample import route_trial as trial
from triage import route_prompt


@pytest.fixture(autouse=True)
def profiles(monkeypatch):
    supplied = []
    monkeypatch.setattr(trial.witnesses, "_trials", lambda: iter(supplied))
    return supplied


@pytest.fixture
def panel_inputs(profiles):
    examples = [trial.witnesses._compare(_summary(slow=slow)) for slow in (0, 3, 5)]
    for family in range(8):
        for index, example in enumerate(examples, 1):
            profiles.append((f"hidden{family}-r{index}", *example))
    return profiles


@pytest.mark.parametrize(
    "orders, slow, expected",
    [
        (0, 0, [0, "U", 0, 0, "U", 0, 0]),
        (0, 3, [0, "N", 3, 1, "U", 0, 0]),
        (7, 0, [0, "U", 0, 0, "N", 7, 1]),
    ],
)
def test_no_examples_is_unknown_but_counterexamples_are_zero(orders, slow, expected):
    stat = {
        "requests": 100,
        "checkout_attempts": orders,
        "slow_180ms": slow,
        "checkout_p50_ms": 20 if orders else None,
    }
    for shown in (None, 0):
        assert trial._values(stat, (0, 0), shown, 2) == expected


@pytest.mark.parametrize(
    "orders, slow, median, ends, baseline, lower, upper",
    [
        (
            7,
            3,
            20,
            (0, 3),
            [None, "U", None, 0, "N", None, 1],
            [0, "N", 3, 2, "N", 7, 1],
            [3, "Y", 0, 2, "N", 4, 1],
        ),
        (
            3,
            10,
            200,
            (2, 3),
            [None, "N", None, 1, "U", None, 0],
            [2, "N", 8, 1, "N", 1, 2],
            [3, "N", 7, 1, "Y", 0, 2],
        ),
    ],
)
def test_first_proof_can_precede_an_exact_count(orders, slow, median, ends, baseline, lower, upper):
    stat = {"requests": 100, "checkout_attempts": orders, "slow_180ms": slow, "checkout_p50_ms": median}
    assert trial._values(stat, ends, None, 2) == baseline
    assert trial._values(stat, ends, ends[0], 2) == lower
    assert trial._values(stat, ends, ends[1], 2) == upper


def test_even_median_can_exclude_the_last_slow_order_only_below_90():
    stat = {"requests": 4, "checkout_attempts": 2, "slow_180ms": 1, "checkout_p50_ms": 89.5}
    assert trial._values(stat, (0, 0), None, 1) == [0, "N", 1, 1, "N", 2, 1]
    # With two orders, [0, 180] and [90, 90] yield the same median.
    assert trial._values(stat | {"checkout_p50_ms": 90}, (0, 1), None, 1) == [None, "U", None, 0, "N", None, 1]


def test_two_equal_integer_witnesses_cannot_establish_a_unique_float_count():
    # Orders [180,180] and [179.5,180.5] both have median 180. The latter
    # can leave one other slow request while preserving the rounded p99.
    stat = {"requests": 4, "checkout_attempts": 2, "slow_180ms": 2, "checkout_p50_ms": 180}
    with pytest.raises(ValueError, match="uncertain exact count"):
        trial._values(stat, (2, 2), None, 1)


@pytest.mark.parametrize(
    "ends,shown,reason",
    [
        ((0, 2), None, "uncertain binary label"),
        ((0, 3), 2, "not a witnessed measurement"),
        ((0, 4), None, "uncertain exact count"),
    ],
)
def test_insufficient_or_incompatible_witnesses_abort(ends, shown, reason):
    stat = {"requests": 100, "checkout_attempts": 7, "slow_180ms": 3, "checkout_p50_ms": 20}
    with pytest.raises(ValueError, match=reason):
        trial._values(stat, ends, shown, 2)


@pytest.mark.parametrize("arrival", [1, 2])
@pytest.mark.parametrize("side", [0, 1])
def test_only_the_supplement_changes_between_presentations(side, arrival):
    row, pair = trial.witnesses._compare(_summary())
    summary, full, short = [
        trial._make(arm, "hidden", row, pair, side=side, arrival=arrival, counter=len)
        for arm in ("summary", "routes", "one_count")
    ]
    stat, snapshot = pair[side]
    count = (0, 3)[side]
    assert summary["expected"] == [None, "U", None, 0, "N", None, 1]
    assert (
        full["expected"]
        == short["expected"]
        == [count, "Y" if count else "N", 3 - count, arrival, "N", 7 - count, 1]
    )
    assert summary["tokens"] == 0
    original = summary["text"].split("\n", 1)[1]
    assert "后一时段" in original and "同批前端" not in original
    for item, detail in [
        (full, route_prompt.section(stat, snapshot)),
        (short, f"同批前端 HTTP 完成记录中，下单尝试耗时 ≥180 毫秒的共 {count} 笔。"),
    ]:
        body = item["text"].split("\n", 1)[1]
        extra = ("\n" if arrival == 1 else "\n同时取回第 1 轮原批次的附表。\n") + detail
        assert body.count(extra) == 1 and body.replace(extra, "") == original
        assert (body.index(extra) < body.index("\n第 2 轮\n")) == (arrival == 1)
        # len is a deterministic stand-in for the optional tokenizer.
        assert item["tokens"] == len("\n\n" + detail)


@pytest.mark.parametrize("issue", ["different observations", "witness disagrees with table"])
def test_unshown_side_must_also_be_verified(issue):
    row, pair = trial.witnesses._compare(_summary())
    if issue == "different observations":
        pair[1][0]["requests"] += 1
    else:
        row["maximum"]["buckets"] = []
    with pytest.raises(ValueError, match=issue):
        trial._make("summary", "hidden", row, pair, side=0, arrival=1, counter=None)


def test_panel_assignment_is_stable_balanced_and_matched_across_formats(panel_inputs):
    groups = trial.panels()
    panel_inputs.reverse()
    assert trial.panels() == groups
    assert len(groups) == 9
    assert len({r["id"] for rows in groups.values() for r in rows}) == 72
    for rows in groups.values():
        assert len(rows) == 8 and len({r["arm"] for r in rows}) == 1
        assert len({r["profile"].split("-")[0] for r in rows}) == 8
    profiles = {}
    for arm in trial.ARMS:
        items = [r for rows in groups.values() for r in rows if r["arm"] == arm]
        assert Counter(r["side"] for r in items) == {0: 12, 1: 12}
        assert Counter(r["arrival"] for r in items) == {1: 12, 2: 12}
        assert Counter(r["profile"] for r in items) == Counter(k for k, _, _ in panel_inputs)
        profiles[arm] = {r["profile"]: (r["side"], r["arrival"]) for r in items}
    assert profiles["summary"] == profiles["routes"] == profiles["one_count"]


@pytest.mark.parametrize("failure", ["duplicate", "missing", "unavailable", "collision"])
def test_panel_creation_rejects_incomplete_or_ambiguous_inputs(panel_inputs, monkeypatch, failure):
    if failure == "duplicate":
        panel_inputs.append(panel_inputs[0])
    elif failure == "missing":
        panel_inputs.pop()
    elif failure == "unavailable":
        panel_inputs[0] = (panel_inputs[0][0], {}, None)
    else:
        original = trial._hash
        monkeypatch.setattr(
            trial, "_hash", lambda kind, *args: "0" * 64 if kind == "question" else original(kind, *args)
        )
    with pytest.raises(ValueError):
        trial.panels()


def test_commitment_binds_anonymous_packets_and_answers_but_not_pricing(panel_inputs, tmp_path):
    groups = trial.panels()
    seal = trial.seal(groups)
    assert trial.seal(trial.panels(counter=len)) == seal
    assert trial.seal(dict(reversed(list(groups.items())))) == seal
    key = next(iter(groups))
    for change in ("answer", "text", "order"):
        altered = deepcopy(groups)
        if change == "answer":
            altered[key][0]["expected"][1] = "private answer"
            assert trial.packet(altered[key]) == trial.packet(groups[key])
        elif change == "text":
            altered[key][0]["text"] += "."
        else:
            altered[key].reverse()
        assert trial.seal(altered) != seal

    out = tmp_path / "anonymous"
    trial.export(groups, out)
    assert {p.name for p in out.iterdir()} == {"commitment.sha256", *(f"{k}.txt" for k in groups)}
    assert (out / "commitment.sha256").read_bytes() == (seal + "\n").encode("ascii")
    for k, rows in groups.items():
        public = trial.packet(rows)
        assert (out / f"{k}.txt").read_bytes() == public.encode("utf8")
        assert re.findall(r"^题号 ([a-f0-9]{8})$", public, re.MULTILINE) == [r["id"] for r in rows]
        assert not any(
            word in public for word in ("hidden", "buckets", "expected", "visitor-", "private", *trial.ARMS)
        )
    with pytest.raises(FileExistsError):
        trial.export(groups, out)
