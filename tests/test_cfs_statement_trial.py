import pytest

from scripts import cfs_statement_trial as trial


def test_full_original_views_are_identical_and_the_new_fields_separate_both_factors():
    panels = [trial.views(world)[1] for world in "ABCD"]
    for arm in "PG":
        assert len({v[arm].encode("utf8") for v in panels}) == 1
    a, b, c, d = panels
    assert a["C"] == c["C"] != d["C"] == b["C"]
    assert len({v["T"] for v in panels}) == 4
    for v in panels:
        assert "各计数序列的采样端点不一致" in v["P"]
        assert v["T"].startswith(v["C"]) and v["C"].startswith(v["P"])
        assert v["G"].startswith(v["P"]) and v["G"].count('"throttled":"4/200"') == 2


def test_known_margins_and_truth_are_consistent_without_reading_any_model_output():
    rows = trial.plan()
    assert len(rows) == len({j["prompt"] for j in rows}) == 32
    expected = trial.summarize([r | {"given": r["expected"]} for r in rows])
    assert expected["consistent_pairs"] == 16 and expected["exact"] == 32
    assert [expected[f"withdraw_{i}"] for i in range(3)] == [10, 6, 16]
    assert expected["first_always_1"] == 3
    assert expected["unknown"] == 28
    assert expected["contradict"] == 10
    assert expected["support"] == 26


@pytest.mark.parametrize(
    "world,counts,ts",
    [("A", "4", "12"), ("B", "0", "12"), ("C", "4", "00"), ("D", "0", "00")],
)
def test_exposed_raw_evidence(world, counts, ts):
    inventory, v = trial.views(world)
    assert inventory[trial.TARGET] == ["app", "log"]
    assert f'"orders-b31-by/app":"{counts}/100"' in v["T"]
    assert f'"orders-b31-by/app":["2025-01-01T12:00:{ts}.000+00:00"' in v["T"]


def test_missing_or_changed_plan_cannot_call_a_model(monkeypatch, tmp_path):
    root = tmp_path / "check"
    monkeypatch.setattr(trial, "call", lambda *a, **kw: pytest.fail("no calls"))
    with pytest.raises(ValueError):
        trial.execute(root, "run")
    trial.execute(root, "freeze")
    with pytest.raises(FileNotFoundError):
        trial.execute(root, "audit")
    (root / "plan.json").write_text("{}")
    with pytest.raises(ValueError):
        trial.execute(root, "run")


def test_invalid_attempt_stays_in_denominator_and_is_not_a_verdict():
    jobs = trial.plan()
    rows = [j | {"given": j["expected"]} for j in jobs]
    rows[0]["given"] = None
    totals = trial.summarize(rows)
    assert totals["invalid"] == 1 and totals["sessions"] == 32 and totals["exact"] == 31
    assert totals["consistent_pairs"] == 15
    assert sum(totals[k + "_right"] for k in trial.STATES) == 62
    assert sum(totals[k] for k in trial.STATES) == 64
