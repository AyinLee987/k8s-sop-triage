import pytest

from scripts import recovery_logs_trial as trial


def test_recovered_line_hidden_by_exit_status():
    data = trial.get(trial.LEDGER)
    result = trial.summarize(data)
    recovered = result["recovered"]
    assert recovered["stable"] == recovered["direct"] == recovered["success"] == 3
    assert recovered["found_in_combined"] == recovered["split_line"] == 3
    assert recovered["split_error"] == recovered["nonzero"] == recovered["hidden"] == 2
    assert recovered["discarded"] == recovered["helper_missing"] == 2
    assert recovered["kept"] == recovered["shown"] == 1
    wait = result["waiting"]
    assert wait["transition"] == 1 and wait["missing"] == 2 and not wait["stable"]
    for batch in data:
        row = batch["records"]["recovered"]
        assert row["display"]["shown"] == int(batch["mode"] == "single")
        assert row["pages"]["history"]["out"] == row["pages"]["split"]["out"]


@pytest.mark.parametrize(
    "change",
    ["status", "invented", "exit", "error", "time", "body", "mode", "count", "missing"],
)
def test_reject_unsupported_ledger(change):
    data = trial.get(trial.LEDGER)
    r = data[0]["records"]["recovered"]
    if change == "status":
        r["pages"]["previous"]["code"] = 0
    if change == "invented":
        r["display"]["shown"] = 1
    if change == "exit":
        r["before"][-1] = 0
    if change == "error":
        r["pages"]["current"]["out"] = trial.MISSING
    if change == "time":
        data[0]["start"] = data[0]["end"]
    if change == "body":
        r["pages"]["previous"]["out"] += "unknown"
    if change == "mode":
        data.reverse()
    if change == "count":
        r["display"]["previous"] = 1
    if change == "missing":
        del r["pages"]["helper"]
    with pytest.raises(ValueError):
        trial.summarize(data)
