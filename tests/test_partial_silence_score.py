"""R415 synthetic control days and event periods only."""

import json

from scripts.partial_silence_score import score


def page(day, main=None, early3=None, early5=None, late=None, testable=True):
    picks = {
        "main": main,
        "early3": early3,
        "early5": early5,
        "late": late,
        "fixed": "db_003",
        "mapped": "db_003" if main else None,
        "absent": "db_003",
        "share": None,
    }
    return {
        "day": day,
        "picks": picks,
        "modes": {
            m: {
                "state": "suggest" if picks[m] else "none",
                "silent": [],
                "testable": testable,
            }
            for m in ("main", "early3", "early5")
        },
    }


def sample():
    pages = {f"d{i}": page("d", "db_003" if i == 0 else None) for i in range(20)}
    pages["e0"] = page("e", testable=False)
    labels = {}
    for i in range(45):
        k = f"incident{i}"
        target = "db_003" if i < 2 else "db_004"
        if i < 4:
            labels[k] = {"level": "service", "component": target, "reason": "db close"}
            pages[k] = page(
                "d",
                target if i < 3 else None,
                "db_005" if i == 0 else None,
                target if i == 0 else None,
                target,
            )
        else:
            labels[k] = {
                "level": "node" if i == 4 else "pod",
                "component": "other",
                "reason": "delay",
            }
            pages[k] = page("e")
    return pages, labels


def test_thresholds_days_and_first_detection():
    p, l = sample()
    result = score(p, l)
    assert json.loads(json.dumps(result)) == result and result["passed"]
    assert result["first_minute"]["incident0"] == 3
    assert result["first_correct_minute"]["incident0"] == 5
    assert result["first_correct_minute"]["incident3"] == 11
    assert result["methods"]["main"]["miss"] == ["incident3"]
    assert result["methods"]["late"]["hit"] == 4
    assert result["methods"]["mapped"]["wrong_db"] == ["incident2"]
    assert result["vs_mapped"] == {"gain": ["incident2"], "loss": []}
    assert len(result["methods"]["fixed"]["other"]) == 41
    assert result["days"]["e"]["unlabelled"]["methods"]["main"]["testable_rate"] is None
    m = result["unlabelled"]["methods"]["main"]
    assert m["testable_rate"] == 0.05 and m["rate"] == 1 / 21
    assert "late" not in result["unlabelled"]["methods"]


def test_whole_silence_is_neither_confirmation_nor_a_reason_to_drop_target():
    p, l = sample()
    p["incident2"] = page("d")
    p["incident2"]["modes"]["main"].update(state="whole", silent=["db_004", "docker_a"])
    out = score(p, l)
    assert not out["passed"] and not out["gate"]["hits"]
    assert out["silent_target"]["main"] == ["incident2"]
    assert out["modes"]["main"]["states"]["whole"] == 1
    assert out["methods"]["main"]["miss"] == ["incident2", "incident3"]


def test_wrong_database_or_other_fault_each_stop():
    p, l = sample()
    p["incident3"] = page("d", "db_003")
    out = score(p, l)
    assert not out["passed"] and not out["gate"]["no_wrong_db"]
    assert out["vs_mapped"]["gain"] == ["incident2"]
    p, l = sample()
    p["incident4"] = page("e", "db_003")
    out = score(p, l)
    assert (
        out["methods"]["main"]["other"]
        == out["methods"]["main"]["node"]
        == ["incident4"]
    )
    assert not out["passed"] and not out["gate"]["no_other"]
    assert out["other_by_level"]["node"]["suggested"]["main"] == 1
    assert out["other_by_reason"]["delay"]["n"] == 41


def test_budget_requires_nonempty_testable_control_windows():
    p, l = sample()
    p["d1"] = page("d", testable=False)
    out = score(p, l)
    assert not out["gate"]["budget"] and not out["passed"]
    out = score({k: p[k] for k in l}, l)
    assert not out["gate"]["testable"] and not out["passed"]
