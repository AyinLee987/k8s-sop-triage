"""Independent barrier permutations, without service caches or log data."""

from itertools import permutations

import pytest

from experiments.business import checkout_overlap as trial


def _row(order, shared, forward):
    keys = [0 if shared else i for i in range(5)]
    events = []
    for i, key in enumerate(keys):
        events.extend([key if forward else 5 + 2 * i, key, key if forward else 6 + 2 * i])
    events.extend(keys[i] for i in order)
    aliases = list(dict.fromkeys(events))
    return {"shared": shared, "release": list(order), "aliases": [aliases.index(k) + 1 for k in events]}


def _records(forward):
    return [_row(p, s, forward) for p in permutations(range(5)) for s in (False, True)]


@pytest.mark.parametrize("forward", [True, False])
def test_full_schedule_and_correct_and_undecided_are_distinct(forward):
    groups = trial._check(_records(forward), forward)
    for scenario, table in groups.items():
        assert (table["panels"], table["orders"]) == (120, 600)
        for kind in ("first", "last"):
            assert table[kind + "_wrong"] == 480 and table[kind + "_correct"] == 120
            assert table[kind + "_complete"] == 1 and not table[kind + "_unresolved"]
        supported = forward and scenario == "independent"
        assert table["trace_complete"] == (120 if supported else 0)
        assert table["trace_correct"] == (600 if supported else 0)
        assert table["trace_unresolved"] == (0 if supported else 600)
        assert not table["trace_wrong"]


def test_equivalent_traces_cannot_identify_orders_from_receiver_sequence():
    decisions = set()
    for schedule in permutations(range(5)):
        data = _row(schedule, True, True)
        result = trial._candidate_rows(list(zip(trial._EVENTS, data["aliases"], strict=True)))
        decisions.add(tuple(result["trace"]))
    assert decisions == {(None,) * 5}


def test_logical_position_matters_even_if_two_conversions_share_the_order_trace():
    data = _row([4, 0, 2, 1, 3], False, True)
    rows = list(zip(trial._EVENTS, data["aliases"], strict=True))
    assert trial._candidate_rows(rows)["trace"] == [14, 2, 8, 5, 11]
    # Move a single payment to the trace of another. Both links become ambiguous.
    rows[15] = ("charge", 1)
    assert trial._candidate_rows(rows)["trace"] == [None, None, 8, 5, 11]


@pytest.mark.parametrize("forward", [True, False])
@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "duplicate",
        "order",
        "shared",
        "unknown",
        "empty",
        "extra",
        "type",
        "foreign",
        "dropped",
        "clock",
    ],
)
def test_refuse_partial_reordered_or_inconsistent_batches(forward, change):
    rows = _records(forward)
    data = rows[120]
    if change == "missing":
        rows.pop()
    if change == "duplicate":
        rows[-1] = rows[1]
    if change == "order":
        data["release"].reverse()
    if change == "shared":
        data["shared"] = 0
    if change == "unknown":
        data["other"] = 1
    if change == "empty":
        data["aliases"].clear()
    if change == "extra":
        data["aliases"].append(1)
    if change == "type":
        data["aliases"][0] = True
    if change == "foreign":
        data["aliases"][-1] = 21
    if change == "dropped":
        data["aliases"][-1] = data["aliases"][-2]
    if change == "clock":
        data["aliases"][2] = data["aliases"][4]
    with pytest.raises(ValueError):
        trial._check(rows, forward)


def test_wrong_method_shape_never_guesses_a_terminal_conversion():
    rows = list(zip(trial._EVENTS, _row(range(5), False, True)["aliases"], strict=True))
    rows[0], rows[1] = rows[1], rows[0]
    with pytest.raises(ValueError):
        trial._candidate_rows(rows)


def test_cli_quiet_without_cached_checkout(tmp_path, capsys):
    with pytest.raises(SystemExit) as bad:
        trial.main(["--source", str(tmp_path)])
    assert bad.value.code == 2
    out = capsys.readouterr()
    assert not out.out and str(tmp_path) not in out.err


def _lineage(forward):
    rows = _records(forward)
    for row in rows:
        ids = []
        for i in range(1, 6):
            ids.extend([i, i, i] if forward else [0, i, 0])
        row["orders"] = ids + [i + 1 for i in row["release"]]
    return rows


@pytest.mark.parametrize("forward", [True, False])
def test_local_checkout_ancestors_disambiguate_shared_traces_only_after_propagation(forward):
    rows = _lineage(forward)
    result = trial._check(rows, forward, lineage=True)
    for key, table in result.items():
        assert table["ancestor_correct"] == (600 if forward else 0)
        assert table["ancestor_wrong"] == 0
        assert table["ancestor_unresolved"] == (0 if forward else 600)
        assert table["trace_correct"] == (600 if forward and key == "independent" else 0)
        if forward:
            assert (table["missing_parent_controls"], table["held"], table["retained"]) == (2400, 2400, 9600)


@pytest.mark.parametrize("index", range(20))
def test_missing_span_in_one_shared_branch_does_not_backfill_from_another(index):
    row = _lineage(True)[-1]
    owners = row["orders"]
    missing = owners[index] - 1
    owners[index] = 0
    want = [None if i == missing else 3 * i + 2 for i in row["release"]]
    assert trial._by_order(row["aliases"], owners) == want


@pytest.mark.parametrize("issue", ["zero", "wrong", "bool", "extra", "truncated", "duplicated", "merged"])
def test_invalid_parent_evidence_cannot_validate_a_complete_measurement(issue):
    rows = _lineage(True)
    keys = rows[1]["orders"]
    if issue == "zero":
        keys[0] = 0
    if issue == "wrong":
        keys[0] = 10
    if issue == "bool":
        keys[0] = True
    if issue == "extra":
        keys.append(1)
    if issue == "truncated":
        keys.pop()
    if issue == "duplicated":
        keys[-2] = keys[-1]
    if issue == "merged":
        keys[:] = [1] * len(keys)
    with pytest.raises(ValueError):
        trial._check(rows, True, lineage=True)


def test_trace_disagreement_and_parent_collision_block_only_involved_branches():
    data = _lineage(True)[0]
    aliases = data["aliases"]
    owners = data["orders"]
    aliases[0] = 2
    assert trial._by_order(aliases, owners) == [None, 5, 8, 11, 14]
    owners[7] = 4
    assert trial._by_order(aliases, owners) == [None, 5, None, None, 14]


def test_permuted_payment_projection_is_scored_not_discarded():
    rows = _lineage(True)
    keys = rows[1]["orders"]
    keys[-2], keys[-1] = keys[-1], keys[-2]
    table = trial._check(rows, True, lineage=True)["shared"]
    assert table["ancestor_wrong"] == 2 and table["ancestor_correct"] == 598
    assert table["ancestor_complete"] == 119 and table["ancestor_unresolved"] == 0


def test_mislinked_charge_traces_reach_the_actual_score():
    rows = _lineage(True)
    keys = rows[0]["aliases"]
    keys[-2], keys[-1] = keys[-1], keys[-2]
    table = trial._check(rows, True, lineage=True)["independent"]
    assert table["trace_wrong"] == 2 and table["trace_correct"] == 598
    assert table["ancestor_unresolved"] == 2 and table["ancestor_correct"] == 598
    assert table["ancestor_wrong"] == 0


def test_swaps_in_one_shared_trace_cannot_be_rejected_by_trace_equality():
    rows = _lineage(True)
    results = trial._exchange(rows)
    for family, table in results.items():
        assert table["panels"] == 1200 and table["orders"] == 6000 and table["correct"] == 3600
        assert (table["wrong"], table["unresolved"]) == ((2400, 0) if family == "shared" else (0, 2400))
    assert rows == _lineage(True)


def test_mutually_exclusive_probe_modes(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        trial.main(["--source", str(tmp_path), "--lineage", "--exchange"])
    assert error.value.code == 2 and not capsys.readouterr().out
