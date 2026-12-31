from copy import deepcopy

import pytest

from scripts import option_feedback as f

SERVICES = ["alpha", "beta", "gamma"]


def row():
    return {
        "service": "alpha",
        "claim": "beta",
        "dispatch": "hold",
        "votes": ["beta"] * 2,
    }


def test_select_is_bounded_deterministic_and_paired():
    rows = {f"z{i}": {"first": row(), "S": row()} for i in range(18)}
    original = deepcopy(rows)
    chosen = f.select(rows)
    assert len(chosen) == 24
    assert chosen == f.select(dict(reversed(rows.items())))
    jobs = f.jobs(chosen)
    assert len(jobs) == 48
    for k, r in chosen:
        assert sorted(x[2] for x in jobs.values() if x[:2] == [k, r]) == [
            "generic",
            "verified",
        ]
    assert rows == original


def test_empty_review_keeps_valid_seal():
    task = f.stage([], {"p": {"services": SERVICES}}, {}, {})
    assert not task.jobs and not task.prompts
    assert task.seal()["shape"] == f.h.digest(f.s.schema(SERVICES, False))


def test_skip_conflicts_unchecked_and_send():
    rows = {
        "z": {
            "first": row(),
            "plain": None,
            "extra": dict(row(), dispatch="send"),
            "E": dict(row(), votes=["", "beta"]),
            "S": dict(row(), votes=[None, None]),
        }
    }
    assert f.select(rows) == [["z", "first"]]


@pytest.mark.parametrize("origin", f.a.ORIGINS)
def test_matched_prompts_and_schemas(origin):
    fields = {
        "service": "alpha",
        "dispatch": "hold",
        "evidence": "首选 beta，但格式缺少该选项。",
    }
    if origin == "first":
        fields.update(read="no", priority=31)
    if origin == "E":
        fields = dict(reversed(fields.items()))
    task = f.stage(
        [["case", origin]],
        {"case": {"services": SERVICES}},
        {("case", origin): fields},
        {("case", origin): "prior"},
    )
    assert list(task.schema["properties"]) == ["service", "dispatch", "evidence"]
    assert len(task.jobs) == 2
    for j, (_, _, arm) in task.jobs.items():
        text = task.prompts[j]
        assert text == "\n".join(
            (
                "prior",
                f.h.encode({"原答": fields, "候选": SERVICES}),
                f.TAIL,
                f.ASK[arm],
            )
        )
        assert "case" not in text and "beta" not in f.ASK[arm]
        out = task.decode(
            j, {"service": "beta", "dispatch": "send", "evidence": "observed"}
        )
        assert out["service"] == "beta" and out["dispatch"] == "send" and out["order"]


def reader_pair():
    tickets = [f"z{i}" for i in range(9)]
    rows = {k: {"E": row()} for k in tickets}
    jobs = {"001": [1, "E", *tickets], "002": [2, "E", *reversed(tickets)]}
    records = {
        j: {"issue": "", "marks": {"votes": [""] * 9}, "usage": [900, 30, 800]}
        for j in jobs
    }
    records["001"]["marks"]["votes"][0] = "beta"
    records["002"]["marks"]["votes"][-1] = "beta"
    src = {"reader": {"tag": "frozen"}, "jobs": jobs, "rows": rows}
    return src, {"seal": src["reader"], "jobs": deepcopy(jobs), "records": records}


def test_votes_are_matched_by_ticket_and_pass():
    src, part = reader_pair()
    assert f.select(f.recover(src, part, SERVICES)) == [["z0", "E"]]
    part["records"]["001"].update(issue="exit", marks=None, usage=None)
    rows = f.recover(src, part, SERVICES)
    assert rows["z0"]["E"]["votes"] == [None, "beta"]
    assert f.select(rows) == []


@pytest.mark.parametrize(
    "change", ["slot", "unknown", "self", "missing", "usage", "issue", "seal"]
)
def test_detect_invalid_projection(change):
    src, part = reader_pair()
    record = part["records"]["001"]
    if change == "slot":
        part["jobs"]["002"][2:] = part["jobs"]["001"][2:]
    elif change in ("unknown", "self"):
        record["marks"]["votes"][1] = "bad" if change == "unknown" else "alpha"
    elif change == "missing":
        src["rows"]["z0"]["E"] = None
    elif change == "usage":
        record["usage"][-1] = 901
    elif change == "issue":
        record["issue"] = "bad"
    else:
        part["seal"] = {}
    with pytest.raises(ValueError):
        f.recover(src, part, SERVICES)
