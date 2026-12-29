from copy import deepcopy

import pytest

from scripts import history_quota_score as sc

q = sc.task


def test_source_mask_only_changes_values():
    data, jobs = sc.design()
    assert len(jobs) == 58
    slots = sorted({s for s, a, r in jobs.values()})
    same = []
    for s in slots:
        masked = q.appendix(data, s, "M")
        numeric = q.appendix(data, s, "V")
        if masked == numeric:
            same.append(s)
        projected = deepcopy(numeric)
        for item in projected:
            for field, values in [
                ("两版", ["原CPU上限毫核", "新CPU上限毫核"]),
                ("Pod指标", ["限流周期", "可运行周期"]),
            ]:
                if field in item:
                    for name in values:
                        assert type(item[field][name]) is int
                        item[field][name] = q.MASK
        assert projected == masked
    assert same == ["FV08-r1"]
    assert all(r in (1, 2) for _, _, r in jobs.values())


def test_no_label_key_or_target_in_prompt():
    data = q.h.get(q.ROOT / "HOLMES_QUOTA.json")
    for s, arm, _ in q.plan(data).values():
        page = q.h.encode(q.appendix(data, s, arm))
        assert not any(
            t in page
            for t in [s[:4], "真因", "撤回", "config", "限流占比", "票数", "标签"]
        )
        assert ("已遮盖" in page) == (arm == "M" and s != "FV08-r1")


def dummy():
    _, jobs = sc.design()
    return {k: {"marks": [], "issue": "", "usage": [10, 3, 0]} for k in jobs}


def test_hold_is_never_credited_as_model_action():
    rows = dummy()
    _, jobs = sc.design()
    for k, (s, a, r) in jobs.items():
        if a == "V" and r == 1 and s == "FL08-r3":
            rows[k]["marks"] = [
                ["body", 0, [1, 23]],
                ["list", 1, [2, 1, 24]],
                ["list", 2, [1, 0, 12]],
                ["list", 2, [1, 0, 13]],
            ]
    value = sc.summary(rows)["pilot"]["V"][0]
    assert value["true"] == value["held"] == ["FL08-r3.2"]
    assert value["with_hold"]["true"] == []
    assert value["warnings"]["primary"] == value["warnings"]["body"] == 1
    assert value["warnings"]["list"] == 3


def test_shared_failure_kept_invalid_citation_not_applied():
    rows = dummy()
    _, jobs = sc.design()
    for k, (s, a, r) in jobs.items():
        if s == "FV08-r1" and r == 2:
            rows[k] = {"issue": "exit", "marks": None, "usage": None}
        if s == "FV01-r1" and r == 2:
            rows[k]["marks"] = [["list", 2, None]]
    data = sc.summary(rows)
    assert data["cost"]["exit"] == 1
    for a in "MV":
        v = data["pilot"][a][1]
        assert v["missing"] == ["FV08-r1"] and v["warnings"]["invalid"] == 1
        assert not v["early"]


def test_allow_empty_and_reject_unverified_locations():
    empty = sc.summary(dummy())
    for group, extra in (("formal", "FL09-r2.2"), ("pilot", "FV02-r3.2")):
        first, second = empty[group]["old"]
        assert set(first["all"]) | {extra} == set(second["all"])
        assert first["true"] == second["true"]
    changed = dummy()
    changed["001"]["marks"] = [["list", 2, [1, 2, 3]]]
    with pytest.raises(ValueError):
        sc.summary(changed)
    del changed["001"]
    with pytest.raises(ValueError):
        sc.summary(changed)
