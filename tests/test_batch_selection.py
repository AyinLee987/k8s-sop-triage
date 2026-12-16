"""A malformed selection must not expand a paid plan. No real catalog or cluster."""

import sys

import pytest
import test_admission_resume

from scripts import holmes_batch as batch
from scripts import holmes_loop as loop
from scripts import holmes_pilot as pilot
from triage import lifecycle, scenario_selection

admission = test_admission_resume.batch


def case(name, split="dev", **fields):
    return {"id": name, "app": "boutique", "split": split, "answer": {}, **fields}


@pytest.fixture
def selection(tmp_path, monkeypatch):
    catalog = [case("A"), case("B"), case("C"), case("D", "holdout")]
    loads, plans = [], []

    def read(*, split, source):
        loads.append((source, split))
        if source == "all":
            return catalog
        if source == "generated":
            return [catalog[2]]
        return catalog[:2]

    def capture(args, all_sc, ids, plan, *rest):
        plans.append((ids, plan))
        return 0

    def run(*flags):
        monkeypatch.setattr(sys, "argv", ["batch", "--tag", "unit", *flags])
        return batch.main()

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(batch, "load_scenarios", read)
    monkeypatch.setattr(batch, "dispatch", capture)
    return catalog, run, loads, plans


@pytest.mark.parametrize(
    "value", ["", ",", ",,", " ", "A,", "A,,B", ",B", "A, ,B", "unknown", "A,A", "A,a", "A, B"]
)
def test_explicit_invalid_list_never_schedules_even_one_job(selection, tmp_path, value):
    catalog, run, _, plans = selection
    catalog.append(case("a"))
    with pytest.raises(SystemExit) as exc:
        run("--scenarios", value)
    assert exc.value.code == 2
    assert not plans and not (tmp_path / "results").exists()


@pytest.mark.parametrize(
    "flags,expected,reads",
    [
        ([], ["A", "B"], 2),
        (["--source", "generated"], ["C"], 2),
        (["--source", "all"], ["A", "B", "C"], 1),
        (["--source", "all", "--split", "all", "--finalize"], ["A", "B", "C", "D"], 1),
        (["--scenarios", "C,B"], ["C", "B"], 1),
    ],
)
def test_omitted_default_source_and_cli_order_are_preserved(selection, flags, expected, reads):
    _, run, loads, plans = selection
    assert run(*flags) == 0 and len(loads) == reads
    assert plans == [(expected, [(sid, r) for r in (1, 2, 3) for sid in expected])]


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("flags", [[], ["--scenarios", "A"], ["--scenarios", "A", "--finalize"]])
def test_no_catalog_order_can_hide_another_split(selection, tmp_path, flags, first):
    catalog, run, _, plans = selection
    catalog.insert(0 if first else len(catalog), case("A", "holdout"))
    with pytest.raises(SystemExit):
        run(*flags)
    assert not plans and not (tmp_path / "results").exists()


def test_unselected_duplicate_cannot_change_an_explicit_selection(selection):
    catalog, run, _, plans = selection
    catalog.append(case("C", "holdout"))
    assert run("--scenarios", "A", "--repeats", "1") == 0
    assert plans == [(["A"], [("A", 1)])]


@pytest.mark.parametrize("module", [pilot, loop])
@pytest.mark.parametrize("duplicate", [True, False])
def test_single_and_loop_reject_unknown_or_ambiguous_catalog_before_access(
    monkeypatch, tmp_path, module, duplicate
):
    catalog = [case("X", "holdout"), case("X")] if duplicate else [case("Y")]
    monkeypatch.setattr(module, "load_dotenv", lambda: None)
    monkeypatch.setattr(module, "REPO", tmp_path)
    monkeypatch.setattr(module, "load_scenarios", lambda **kw: catalog)
    monkeypatch.setattr(module, "KubectlRunner", lambda **kw: pytest.fail("unexpected cluster access"))
    monkeypatch.setattr(module, "cfg", lambda *a: "test")
    monkeypatch.setattr(sys, "argv", ["example", "X"])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2 and not (tmp_path / "results").exists()


def test_validation_runner_cannot_use_a_shadowed_scenario(admission, monkeypatch):
    invoke, folder, _, attempts = admission
    rows = [case("X", pool="test"), case("X", pool="val")]
    monkeypatch.setattr(lifecycle, "load_scenarios", lambda **kw: rows)
    with pytest.raises(SystemExit, match="duplicate scenario"):
        invoke()
    assert not attempts and not folder.exists()


def test_duplicate_ids_do_not_reveal_catalog_contents():
    hidden = "private-definition"
    with pytest.raises(ValueError) as exc:
        scenario_selection.select([case(hidden), case(hidden)], [hidden])
    assert hidden not in str(exc.value)
