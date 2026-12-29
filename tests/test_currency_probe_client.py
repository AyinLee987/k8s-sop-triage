"""R173. Validate fixed schedule, complete client log and eligibility warnings."""

import json

import pytest

from experiments.business import currency_probe_client as c

NS = "sop-copy-abcdef012345"
IPS = ("10.244.0.70", "10.244.0.80")


def sample():
    rows = []
    for side in "AB":
        rows.append([side, 0, 1, 55, 0, True])
        for i in range(1, 31):
            for j in range(9):
                n = (i - 1) * 8 + j if j else 5 * i
                rows.append([side, i, j, n * c.MS, 0, True])
    return rows


def test_render():
    p = c.pod(NS, 3, IPS)
    server = p["spec"]["containers"][0]
    assert server["image"] == c.IMAGE and server["imagePullPolicy"] == "Never"
    assert not p["spec"]["automountServiceAccountToken"]
    code = server["command"][-1]
    compile(code, "staged", "exec")
    # inspect.getsource sends just this function. Module imports are not carried over.
    import symtable

    def globals_in(table):
        names = {
            s.get_name()
            for s in table.get_symbols()
            if s.is_global() and s.is_referenced()
        }
        for child in table.get_children():
            names.update(globals_in(child))
        return names

    import builtins

    assert globals_in(symtable.symtable(code, "staged", "exec")) - set(
        dir(builtins)
    ) == {"_worker"}
    assert "7000" in code and "3550" not in code
    assert "ProductCatalog" not in code
    assert "CurrencyService/Convert" in code
    assert p["metadata"]["name"] == "currency-check-3"
    for stage, ips in [
        (6, IPS),
        (True, IPS),
        (1, IPS[:1] * 2),
        (2, ("127.0.0.1", IPS[-1])),
    ]:
        with pytest.raises(ValueError):
            c.pod(NS, stage, ips)


def test_complete():
    rows = sample()[::-1]
    text = "\n".join("2026-12-11T12:30:12.1Z " + json.dumps(r) for r in rows)
    parsed = c.parse(text)
    assert parsed == rows
    r = c.analyze(parsed)["B"]
    assert r["rpc"] == {
        "n": 240,
        "p50_ns": 120_500_000,
        "p95_ns": 228_000_000,
        "failures": 0,
        "late": 0,
    }
    assert r["tcp"] == {"n": 30, "slow25": 25, "slow100": 10, "failures": 0, "late": 0}


def test_failures_and_lateness():
    rows = sample()
    rows[1][-1] = False
    rows[2][-1] = False
    rows[3][-2] = 100 * c.MS
    rows[4][-2] = 100 * c.MS + 1
    r = c.analyze(rows)
    assert r["A"]["rpc"] == {
        "n": 240,
        "p50_ns": None,
        "p95_ns": None,
        "failures": 1,
        "late": 1,
    }
    assert r["A"]["tcp"]["failures"] == 1 and r["B"]["rpc"]["failures"] == 0


@pytest.mark.parametrize(
    "index,value",
    [(0, "C"), (1, False), (1, 0), (2, -1), (2, 9), (3, 0), (4, -1), (5, 1)],
)
def test_bad_binding(index, value):
    bad = sample()
    bad[2][index] = value
    with pytest.raises(ValueError):
        c.analyze(bad)


def test_incomplete_series():
    rows = sample()
    for bad in (rows[1:], rows + [rows[-1]], [*rows[1:], rows[1]]):
        with pytest.raises(ValueError):
            c.analyze(bad)
    rows[0][-1] = False
    with pytest.raises(ValueError):
        c.analyze(rows)
