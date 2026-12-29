import pytest

from scripts import history_exit as old


def test_sleeping_or_missing_pod_is_not_exit_evidence():
    text = "Killing Pod/cartservice-12345678-abcde Stopping container server"
    assert old.event({12: (7, "events", text)}, "cartservice") == [7, 12]
    for bad in (
        text + " finishedAt",
        text.replace("Killing", "Starting"),
        text.replace("cartservice", "currencyservice"),
    ):
        with pytest.raises(ValueError):
            old.event({12: (7, "events", bad)}, "cartservice")


def test_aggregate_readback_includes_nonterminal_answers():
    if not (old.hm.ROOT / "v4-learn-S0/FL02-r1.json").exists():
        pytest.skip("requires all three original archives")
    summary = old.read()
    assert summary["n"] == 42 and summary["states"]["complete"] == 37
    assert len({x[0] for x in summary["checks"].values() if x[2] == "exit"}) == 4
    assert summary["checks"]["41"] == ["FL03", 2, "traffic", 1171, 11, 25, 24]
