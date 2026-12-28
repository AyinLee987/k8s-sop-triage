"""Synthetic two-container snapshots, with no prior on status order or count."""

from itertools import permutations, product

import pytest

from scripts.restart_owner_views import judge

UNKNOWN = (None, None, None)
NONE = (False, False, ())
SOME = (True, None, None)


@pytest.mark.parametrize("helper", ["log-shipper", "telemetry"])
@pytest.mark.parametrize("server_count", [0, 1, 7])
@pytest.mark.parametrize("helper_count", [0, 1, 3])
def test_all_declaration_and_status_orders(helper, server_count, helper_count):
    counts = {"server": server_count, helper: helper_count}
    owners = tuple(sorted(name for name, value in counts.items() if value))
    expected = (bool(owners), bool(server_count), owners)
    assert judge("native", [str(sum(counts.values()))]) == (SOME if owners else NONE)
    for declaration, status in product(permutations(counts), repeat=2):
        names = ",".join(declaration)
        values = ",".join(str(counts[name]) for name in status)
        assert judge("named", [names, ",".join(status), values]) == expected
        assert judge("unnamed", [names, values]) == (
            SOME if len(owners) == 1 else expected
        )
        assert judge("first", [declaration[0], str(counts[status[0]])]) == (
            SOME if counts[status[0]] else UNKNOWN
        )


@pytest.mark.parametrize("name", ["0", "a", "2-helper", "a--b", "x" * 63])
def test_valid_dns_labels(name):
    assert judge("named", [f"server,{name}", f"{name},server", "2,0"]) == (
        True,
        False,
        (name,),
    )


@pytest.mark.parametrize(
    "name",
    [
        "",
        "x" * 64,
        "a.b",
        "-a",
        "b-",
        "Upper",
        "a_b",
        "a b",
        "a\n",
        "容器",
        "２",
        "<none>",
    ],
)
def test_invalid_name_even_if_all_counters_positive(name):
    pair = f"server,{name}"
    assert judge("first", [name, "1"]) == UNKNOWN
    assert judge("unnamed", [pair, "1,2"]) == UNKNOWN
    assert judge("named", [pair, pair, "1,2"]) == UNKNOWN


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "-1",
        "+1",
        " 0",
        "1 ",
        "1\n",
        "3.0",
        "0x1",
        "1e3",
        "１",
        "1_000",
        "1 (3s ago)",
        "<none>",
    ],
)
def test_invalid_counts_cannot_support_even_partial_answers(bad):
    assert judge("native", [bad]) == UNKNOWN
    assert judge("first", ["server", bad]) == UNKNOWN
    assert judge("unnamed", ["server,a", f"1,{bad}"]) == UNKNOWN
    assert judge("named", ["server,a", "a,server", f"{bad},1"]) == UNKNOWN


@pytest.mark.parametrize(
    ("mode", "row"),
    [
        ("other", ["1"]),
        (None, ["1"]),
        ([], ["1"]),
        ("first", None),
        ("native", "1"),
        ("native", ("1",)),
        ("native", [1]),
        ("native", [True]),
        ("native", []),
        ("native", ["1,0"]),
        ("native", ["1", "0"]),
        ("first", ["server"]),
        ("first", ["server,a", "1"]),
        ("first", ["server", "0,1"]),
        ("first", [None, "2"]),
        ("unnamed", ["a,b", "1,1"]),
        ("unnamed", ["server,server", "1,1"]),
        ("unnamed", ["server,a", "1"]),
        ("unnamed", ["server,a", "1,2,3"]),
        ("unnamed", ["server,a", "a,server", "1,2"]),
        ("named", ["server,a", "1,0"]),
        ("named", ["server,a", "a,server", "1,0", "more"]),
        ("named", ["server,a", ["a", "server"], "1,0"]),
        ("named", ["server,a", "server,b", "0,0"]),
        ("named", ["server,a", "a,a", "1,1"]),
        ("named", ["server,a", "server", "0,0"]),
        ("named", ["server,a", "server,a,a", "1,0"]),
        ("named", ["server,a,a", "server,a", "1,0"]),
        ("named", ["server,server", "server,server", "1,0"]),
        ("named", ["a,b", "b,a", "1,0"]),
        ("named", ["server,a", "a,server", "1"]),
        ("named", ["server,a", "a,server", "1,2,3"]),
    ],
)
def test_invalid_shape_or_unbound_identity(mode, row):
    assert judge(mode, row) == UNKNOWN
