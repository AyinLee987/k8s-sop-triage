from copy import deepcopy

import pytest

from scripts import queue_sessions as s


def entry(page):
    return {
        "service": page["services"][0],
        "dispatch": "hold",
        "read": "no",
        "priority": 42,
        "evidence": "sample",
    }


def test_pinned_coverage():
    pages = s.inputs()
    assert len(pages) == 90
    assert all(len(p["metrics"]) == len(p["trace"]) == 20 for p in pages.values())
    assert sum(sum(p["spans"]) for p in pages.values()) == 28748453
    assert sorted(p["samples"][1] for p in pages.values()) == [210, 284] + [600] * 88
    assert len({tuple(p["services"]) for p in pages.values()}) == 1
    assert len(pages["q001"]["services"]) == 16


def test_first_cannot_read_traces_and_both_branches_share_prefix():
    pages = s.inputs()
    task = s.stage(pages)
    records = {(k,): entry(p) for k, p in pages.items()}
    last = s.stage(pages, records)
    assert len(last.jobs) == 180
    for j, (k,) in task.jobs.items():
        text = task.prompts[j]
        assert k not in text and "inject_time" not in text and "parquet" not in text
        assert all(
            field not in text
            for field in ('"operation"', '"change"', '"fault"', '"spans"', '"truth"')
        )
        page = pages[k]
        altered = {**page, "trace": [{"service": "hidden"}]}
        assert s.prompt(altered) == text
        for branch in s.BRANCHES:
            visible = s.prompt(page, records[k,], branch)
            rewritten = s.prompt(altered, records[k,], branch)
            assert (visible == rewritten) == (branch == "plain")
            assert s.h.encode(records[k,]) in visible
        empty = s.prompt(page, records[k,], "plain")
        extra = s.prompt(page, records[k,], "extra")
        assert extra.replace(s.h.encode(page["trace"]), "[]") == empty


@pytest.mark.parametrize(
    "name,value",
    [
        ("priority", True),
        ("priority", -1),
        ("priority", 101),
        ("read", "maybe"),
        ("service", "nowhere"),
        ("dispatch", "yes"),
        ("evidence", " "),
    ],
)
def test_reject_bad_first(name, value):
    page = s.inputs()["q001"]
    with pytest.raises(ValueError):
        s.record({**entry(page), name: value}, s.schema(page["services"], True))


def test_missing_is_not_a_vote():
    pages = s.inputs()
    task = s.stage(pages)
    records = {
        j: {"marks": task.decode(j, entry(pages[k])), "usage": None, "issue": ""}
        for j, (k,) in task.jobs.items()
    }
    records["001"] = {"marks": None, "usage": None, "issue": "exit"}
    part = {"jobs": task.jobs, "seal": task.seal(), "records": records}
    decisions, selected = s.selection(pages, part)
    key = task.jobs["001"][0]
    assert decisions[key] is None
    assert all(key not in selected[m] for m in s.policy.BUDGETED)
    bad = deepcopy(part)
    bad["jobs"]["001"] = ["q000"]
    with pytest.raises(ValueError):
        s.selection(pages, bad)


def test_inventory_frozen():
    assert s.source.candidates(
        ["time", "time.1", "a-db_cpu", "z_latency-50", "b_mem"]
    ) == {"a", "b"}
    with pytest.raises(ValueError):
        s.source.inventory({"sha": s.source.REV, "siblings": []})
