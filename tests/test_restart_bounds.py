"""Cumulative restart evidence, independent of pod identities and planned faults."""

from itertools import permutations, product

import pytest

from scripts import restart_owner_trial as trial
from scripts.restart_bounds import reference

POD = "sample-1"
HEADERS = {
    "first": "NAME FIRST RESTARTS",
    "named": "NAME DECLARED STATUS RESTARTS",
    "unnamed": "NAME DECLARED RESTARTS",
    "native": "NAME READY STATUS RESTARTS AGE",
}


def views(**rows):
    return {
        "tables": {key: f"{HEADERS[key]}\n{POD} {row}\n" for key, row in rows.items()}
    }


def test_eight_recorded_pairs_pass_only_visible_tables():
    batches = trial.load(trial.LEDGER)
    expected = [("NN", "YN", "NY", "YY"), ("YY", "NY", "YN", "NN")]
    for batch, answers in zip(batches, expected, strict=True):
        for pod, answer in zip(trial.PODS, answers, strict=True):
            for start, choice in product(
                ("first", "named"), ("native", "unnamed", "named", "skip")
            ):
                modes = {start, choice} - {"skip"}
                visible = {"tables": {m: batch["tables"][m] for m in modes}}
                if "named" in modes:
                    wanted = answer
                elif choice == "skip" or answer[0] != answer[1]:
                    wanted = "??"
                else:
                    wanted = answer
                assert reference(visible, pod, start, choice) == wanted


@pytest.mark.parametrize("declared", list(permutations(["server", "helper"])))
@pytest.mark.parametrize("status", list(permutations(["server", "helper"])))
@pytest.mark.parametrize(
    "counts,by_slot", [("0,9", "NY"), ("7,0", "YN"), ("2,7", "YY")]
)
def test_name_binding_independent_of_declaration_and_order(
    declared, status, counts, by_slot
):
    names = ",".join(declared)
    batch = views(
        first=f"{declared[0]} {counts.split(',')[0]}",
        named=f"{names} {','.join(status)} {counts}",
        unnamed=f"{names} {counts}",
    )
    expected = by_slot if status[0] == "server" else by_slot[::-1]
    assert reference(batch, POD, "first", "named") == expected
    assert reference(batch, POD, "named", "unnamed") == expected
    assert reference(batch, POD, "named", "skip") == expected
    assert reference(batch, POD, "first", "unnamed") == (
        "YY" if by_slot == "YY" else "??"
    )


@pytest.mark.parametrize(
    ("first", "total", "answer"),
    [
        (0, 0, "NN"),
        (0, 2, "??"),
        (2, 2, "??"),
        (1, 2, "YY"),
        (2, 7, "YY"),
        (10**22, 10**22 + 1, "YY"),
    ],
)
def test_native_combines_exact_counts_without_a_one_restart_cap(first, total, answer):
    batch = views(first=f"server {first}", native=f"2/2 Running {total} (3s ago) 9s")
    assert reference(batch, POD, "first", "native") == answer
    assert reference(batch, POD, "first", "skip") == "??"


def test_hidden_faults_and_unselected_tables_are_ignored():
    batch = views(first="helper 0", named="broken", native="2/2 Running 1 9s")
    batch.update(aux="helper", pods={POD: {"states": [["helper", 0], ["server", 1]]}})
    assert reference(batch, POD, "first", "native") == "??"
    del batch["aux"], batch["pods"], batch["tables"]["named"]
    assert reference(batch, POD, "first", "native") == "??"


@pytest.mark.parametrize(
    ("start", "choice", "rows"),
    [
        ("first", "named", {"first": "server 0", "named": "server,a server,a 1,0"}),
        ("first", "unnamed", {"first": "server 1", "unnamed": "a,server 1,0"}),
        ("first", "unnamed", {"first": "server 1", "unnamed": "server,a 2,0"}),
        ("first", "native", {"first": "server 2", "native": "2/2 Running 1 7s"}),
        (
            "named",
            "native",
            {"named": "a,server a,server 2,1", "native": "2/2 Running 2 7s"},
        ),
        (
            "named",
            "unnamed",
            {"named": "a,server a,server 2,1", "unnamed": "a,server 1,2"},
        ),
        (
            "named",
            "unnamed",
            {"named": "a,server a,server 2,1", "unnamed": "b,server 2,1"},
        ),
    ],
)
def test_inconsistent_screens(start, choice, rows):
    with pytest.raises(ValueError):
        reference(views(**rows), POD, start, choice)


@pytest.mark.parametrize(
    "row",
    [
        "a,b a,b 0,0",
        "server,a a,b 1,0",
        "server,a a,a 1,0",
        "server,a server,a,a 0,0",
        "server,a server 0,0",
        "server,server server,server 0,0",
        "server,a server,a 0",
        "server,a server,a 0,-1",
        "server,a server,a 0,２",
        "server,UP server,UP 1,2",
    ],
)
def test_invalid_visible_bindings(row):
    with pytest.raises(ValueError):
        reference(views(named=row), POD, "named", "skip")


@pytest.mark.parametrize(
    ("batch", "pod", "start", "choice"),
    [
        (None, POD, "first", "skip"),
        ({"tables": None}, POD, "named", "skip"),
        (views(first="server 0"), POD, "first", "named"),
        (views(first="server 0"), "sample-2", "first", "skip"),
        (views(first="server 0"), "sample-5", "first", "skip"),
        (views(first="server 0"), POD, "native", "skip"),
        (views(first="server 0"), POD, "first", "first"),
        (views(first="a,b 1"), POD, "first", "skip"),
        (views(first="server +1"), POD, "first", "skip"),
        (views(first="server 0\nsample-1 server 0"), POD, "first", "skip"),
        (views(first="server 0", native="2/2 Running ? 10s"), POD, "first", "native"),
        (views(first="server 0", native="1/2 Running 0 10s"), POD, "first", "native"),
        (
            {"tables": {"first": "NAME RESTARTS\nsample-1 server 0"}},
            POD,
            "first",
            "skip",
        ),
    ],
)
def test_missing_or_malformed(batch, pod, start, choice):
    with pytest.raises(ValueError):
        reference(batch, pod, start, choice)
