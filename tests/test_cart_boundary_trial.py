"""Independent projections and exhaustive prefix trees for the fixed five cart failures."""

import json
from copy import deepcopy
from itertools import combinations, product

import pytest

from experiments.business import cart_boundary as lab
from experiments.business import cart_boundary_trial as trial
from triage import cart_path_review as plan

NAMES = ("empty_resolver", "dial_failed", "intercepted", "before_write", "after_write")
# Columns deliberately differ from the planner's tie break order.
COLUMNS = ("addresses", "dialed", "admitted", "handled", "units")
TABLE = (
    (0, False, False, False, 0),
    (1, True, False, False, 0),
    (1, True, True, False, 0),
    (1, True, True, True, 0),
    (1, True, True, True, 2),
)
VIEWS = [s for size in range(6) for s in combinations(COLUMNS, size)]


@pytest.fixture
def archive(monkeypatch, tmp_path):
    failed = [
        dict(zip(COLUMNS, values, strict=True), case=k, http=500, catalog="OK", cart="Unavailable")
        for k, values in zip(NAMES, TABLE, strict=True)
    ]
    first = dict(failed[0], case="catalog_error", addresses=1, catalog="Unavailable", cart="none")
    last = dict(failed[-1], case="success", http=302, cart="OK")
    monkeypatch.setattr(lab, "capture", lambda _: [first, *failed, last])
    return lab.run(tmp_path, 3)


@pytest.fixture
def worlds(archive):
    return trial._worlds(archive)


def trees(rows, columns):
    """Enumerate all useful binary trees, including locally more expensive continuations."""
    results = set()
    for k in columns:
        not_set = tuple(row for row in rows if not row[k])
        positive = tuple(row for row in rows if row[k])
        if not not_set or not positive:
            continue
        other = columns - {k}
        for (a, b), (c, d) in product(trees(not_set, other), trees(positive, other)):
            results.add((1 + max(a, c), len(rows) + b + d))
    return results or {(0, 0)}


@pytest.mark.parametrize("visible", VIEWS)
def test_optimal_across_all_distinct_subsets(visible, worlds):
    columns = {COLUMNS.index(k) for k in visible}
    outputs = []
    for i, name in enumerate(NAMES):
        seen = []

        def read(op, seen=seen, i=i):
            assert op in visible and op not in seen
            seen.append(op)
            return TABLE[i][COLUMNS.index(op)]

        observed = trial._replay(worlds, visible, read)
        possible = [j for j, row in enumerate(TABLE) if all(row[k] == TABLE[i][k] for k in columns)]
        assert observed["possible"] == [NAMES[j] for j in possible]
        assert observed["answer"] == (name if len(possible) == 1 else None)
        units = {TABLE[j][-1] for j in possible}
        assert observed["units_in_lab"] == (units.pop() if len(units) == 1 else None)
        assert observed["exhausted"] and len(seen) <= 3
        assert not any(s["redundant"] or s["budget_risk"] for s in observed["steps"])
        outputs.append(len(seen))
    assert (max(outputs), sum(outputs)) == min(trees(TABLE, columns))


def test_second_read_can_lose_the_guarantee_without_determining_the_outcome(archive):
    original = deepcopy(archive)
    report = trial.evaluate(archive)
    assert original == archive
    assert report["summary"] == {
        "fixed_order": {"resolved": 2, "unknown": 3, "calls": 13},
        "keep_first": {"resolved": 5, "unknown": 0, "calls": 13},
        "adaptive": {"resolved": 5, "unknown": 0, "calls": 12},
    }
    assert len(report["visibility"]) == 32
    assert [row["first_risk"] for row in report["replays"]] == [None, 2, 2, 2, 2]
    for idx, row in enumerate(report["replays"]):
        assert row["case"] == NAMES[idx]
        base, fixed, adaptive = (row[key] for key in ("fixed_order", "keep_first", "adaptive"))
        assert base["steps"][0] == fixed["steps"][0]
        assert adaptive["steps"][0]["op"] == "handled"
        if idx > 0:
            assert base["steps"][1]["op"] == "dialed" and base["steps"][1]["redundant"]
            assert fixed["steps"][1]["op"] == "handled"
            assert fixed["steps"][2]["op"] == ("admitted" if idx < 3 else "units")
        if idx < 2:
            assert base["answer"] == row["case"]
        else:
            assert base["possible"] == list(NAMES[2:]) and base["units_in_lab"] is None
        assert adaptive["answer"] == fixed["answer"] == row["case"]
    archive["cases"].reverse()
    assert trial.evaluate(archive) == report


def test_prefix_cannot_peek_at_the_next_reply_or_use_the_name(worlds):
    changed = tuple(plan.World(str(i), w.values) for i, w in enumerate(reversed(worlds)))
    for prefix in ([], [("addresses", 1)], [("handled", False)], [("handled", True)]):
        x = plan.decide(worlds, COLUMNS, prefix)
        y = plan.decide(changed, COLUMNS[::-1], prefix)
        assert x["next"] == y["next"]
        assert x["counts"] == y["counts"]
    # The caller is already known. Two subsequent reads leave a single call.
    x = plan.decide(worlds, COLUMNS, [("addresses", 1), ("dialed", True)])
    assert x["calls_left"] == 1 and x["worst_to_exhaust_evidence"] == 2 and x["budget_risk"]
    assert x["answer"] is None and x["units_in_lab"] is None


def test_unavailable_read_consumes_budget_without_eliminating(worlds):
    out = trial._replay(worlds, COLUMNS, lambda _op: None)
    assert len(out["steps"]) == 3 and out["possible"] == list(NAMES)
    assert not any(s["redundant"] for s in out["steps"])
    assert out["answer"] is out["units_in_lab"] is None
    zero = plan.decide(worlds, COLUMNS, [("units", 0)])
    assert zero["units_in_lab"] == 0 and zero["possible"] == list(NAMES[:-1])
    assert plan.decide(worlds, COLUMNS, [("dialed", False)])["answer"] == "empty_resolver"
    assert plan.decide(worlds, COLUMNS, [("units", None)])["units_in_lab"] is None
    assert plan.decide(worlds, COLUMNS, [("handled", True), ("units", None)])["answer"] is None


@pytest.mark.parametrize(
    "prefix",
    [
        [("addresses", False)],
        [("dialed", 1)],
        [("units", 2.0)],
        [("units", True)],
        [("units", 4)],
        [("addresses", 0), ("handled", True)],
        [("admitted", False), ("units", 2)],
        [("dialed", None), ("dialed", False)],
        [("units",)],
        [("cart", "Unavailable")],
        ["xx"],
        [("units", None), ("dialed", None), ("handled", None), ("addresses", None)],
        33,
    ],
)
def test_conflicting_unavailable_or_invalid_read_rejected(worlds, prefix):
    with pytest.raises(ValueError):
        plan.decide(worlds, COLUMNS, prefix)


@pytest.mark.parametrize("sources", [None, "units", ("unknown",), ["units", "units"]])
def test_bad_source(worlds, sources):
    with pytest.raises(ValueError):
        plan.decide(worlds, sources, [])


def test_invalid_worlds_or_hidden_evidence(worlds):
    for invalid in ([], [worlds[0]] * 2, [None], iter(worlds)):
        with pytest.raises(ValueError):
            plan.decide(invalid, COLUMNS, [])
    for values in ([False, False, 0, 1, True], (True,), (1, True, 0, 1, False), (True, True, -1, 1, True)):
        with pytest.raises(ValueError):
            plan.World("synthetic", values)
    with pytest.raises(ValueError):
        plan.decide(worlds, ["dialed"], [("admitted", False)])


@pytest.mark.parametrize("field", ["revision", "version", "repeats", "cases", "cumulative", "note"])
def test_metadata_required(archive, field):
    del archive[field]
    with pytest.raises(ValueError):
        trial.evaluate(archive)


@pytest.mark.parametrize(
    "key,bad",
    [
        ("revision", "other"),
        ("version", True),
        ("version", 2),
        ("repeats", True),
        ("repeats", 0),
        ("repeats", 21),
        ("note", "changed"),
        ("unexpected", None),
    ],
)
def test_archive_shape(archive, key, bad):
    archive[key] = bad
    with pytest.raises(ValueError):
        trial.evaluate(archive)


def test_numeric_type_in_cumulative_matters(archive):
    archive["cumulative"][-1]["tied_pairs"] = False
    with pytest.raises(ValueError):
        trial.evaluate(archive)


def test_cli_rejects_duplicate_keys_and_preserves_source(archive, tmp_path, capsys):
    path, output = tmp_path / "example", tmp_path / "replay"
    raw = json.dumps(archive)
    args = ["--capture", str(path), "--out", str(output)]
    path.write_text('{"note":"PRIVATE_SENTINEL",' + raw[1:], encoding="utf8")
    with pytest.raises(SystemExit) as error:
        trial.main(args)
    assert error.value.code == 2 and not output.exists()
    err = capsys.readouterr().err
    assert "PRIVATE_SENTINEL" not in err and str(path) not in err
    path.write_text(raw, encoding="utf8")
    assert trial.main(args) == 0
    report = trial.evaluate(archive)
    assert json.loads(capsys.readouterr().out) == report["summary"]
    saved = output.read_bytes()
    assert json.loads(saved) == report and path.read_text(encoding="utf8") == raw
    with pytest.raises(SystemExit):
        trial.main(args)
    assert saved == output.read_bytes()
