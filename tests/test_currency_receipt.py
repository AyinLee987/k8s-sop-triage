from dataclasses import replace

import pytest

from experiments.business import currency_desk as desk
from experiments.business import currency_receipt as trial
from triage.cumulative_peak import Change, Peak, compare
from triage.holmes_io import parse_object

BASE = Peak("pod/thread/lag", "run:01", 5, 12.75)


@pytest.mark.parametrize(
    "patch",
    [
        {"series": "pod/other/lag"},
        {"epoch": "run:02"},
        {"epoch": ""},
        {"series": "   "},
        {"count": False},
        {"count": 1.0},
        {"count": 4},
        {"count": 0},
        {"max_ms": True},
        {"max_ms": float("nan")},
        {"max_ms": float("inf")},
        {"max_ms": -1},
        {"max_ms": 10},
        {"max_ms": 230, "count": 5},
        {"max_ms": None},
    ],
)
def test_invalid_history(patch):
    after = replace(BASE, **({"count": 7} | patch))
    assert compare(BASE, after, uninterrupted=True) is None


def test_pair_is_not_an_interval_timestamp():
    after = replace(BASE, count=7, max_ms=223.5)
    for state in (None, False, 1, "yes"):
        assert compare(BASE, after, uninterrupted=state) is None
    for missing in (None, replace(BASE, count=0), replace(BASE, max_ms=float("nan"))):
        assert compare(missing, after, uninterrupted=True) is None
    assert compare(BASE, after, uninterrupted=True) == Change(True, True)
    assert compare(after, after, uninterrupted=True) == Change(False, False)
    assert compare(after, replace(after, count=8), uninterrupted=True) == Change(True, False)
    assert compare(BASE, replace(BASE, count=30), uninterrupted=True) == Change(True, False)


def test_protocol_only_adds_two_facts(tmp_path):
    target = tmp_path / "sealed"
    trial.prepare(target)
    with pytest.raises(FileExistsError):
        trial.prepare(target)
    rows = desk.cases()
    orig = trial.inputs()
    assert len(orig) == 10 and len(list(target.iterdir())) == 20
    for i, r in enumerate(rows):
        d = orig[i]
        a, b = [trial.packet(i, arm, r, d) for arm in trial.ARMS]
        if i == 7:
            assert a == b and "直方图" not in b
        else:
            assert a != b and b.replace(trial.note(r) + "\n\n", "") == a
            assert "归档补录" not in a and "有增加" in b
            assert trial.note(dict(r, ticks=r["ticks"] + 900)) == trial.note(r)
            assert "没有增加" in trial.note(dict(r, ticks=r["baseline"]["ticks"], early=r["baseline"]["max"]))
        for arm in trial.ARMS:
            (key,) = [k for k, v in trial.assignment().items() if v == (i, arm)]
            assert (target / f"{key}.txt").read_text(encoding="utf8") == trial.packet(
                i, arm, dict(r, mode="other"), d
            )
            with pytest.raises(ValueError):
                trial.packet(i, arm, r, orig[(i + 1) % 10])


def fixture():
    return parse_object(trial.SAMPLE.read_bytes())


@pytest.mark.parametrize(
    "key,value", [("material", "inconsistent"), ("id", True), ("kept", "RHQX"), ("reason", "text")]
)
def test_invalid_row(key, value):
    data = fixture()
    data["runs"][0][key] = value
    with pytest.raises(ValueError):
        trial.summarize(data)


def test_with_and_without_receipt():
    data = fixture()
    for bad in (
        dict(data, model="different"),
        dict(data, effort="other"),
        dict(data, runs=data["runs"][:-1]),
        dict(data, runs=data["runs"][1:] + [data["runs"][1]]),
    ):
        with pytest.raises(ValueError):
            trial.summarize(bad)
    result = trial.summarize(data)
    assert result["scores"] == {
        "repeat": {"resolved": 4, "missed": 0, "gain": 1, "loss": 2},
        "receipt": {"resolved": 9, "missed": 0, "gain": 4, "loss": 0},
    }
    assert result["gate"]["source"]["net"] == 1 and result["gate"]["controls"]["net"] == 4
    assert result["eligible_for_challenge"]
    # A single false exclusion should close the gate even on a case both arms left open.
    (key,) = [k for k, v in trial.assignment().items() if v == (2, "receipt")]
    next(r for r in data["runs"] if r["id"] == key)["kept"] = "Q"
    rerun = trial.summarize(data)
    assert rerun["gate"]["eligible_for_review"] and not rerun["eligible_for_challenge"]
