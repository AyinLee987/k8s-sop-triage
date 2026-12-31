from collections import Counter, defaultdict
from itertools import permutations

import pytest

from scripts import focus_sessions as s


def test_every_ticket_has_three_arms_and_opposite_field_orders():
    jobs = list(s.verified()["jobs"].values())
    assert len(jobs) == 180
    records = defaultdict(list)
    for k, f in jobs:
        records[k].append(f)
    assert len(records) == 60
    for mode in "TM":
        orders = Counter(
            tuple(a[0] for a in group)
            for k, group in records.items()
            if k.endswith(mode)
        )
        assert orders == dict.fromkeys(permutations(s.ARMS), 5)
        assert (
            sum("DI" in group for k, group in records.items() if k.endswith(mode)) == 15
        )
    for k, v in records.items():
        if k.endswith("T"):
            assert ("DI" in v) != ("DI" in records[k[:-1] + "M"])


def test_only_objective_changes_in_single_prompts():
    page = {"候选": ["s"], "message": "read"}
    assert s.prompt(page, "I").replace(s.LOOK, s.CAUSE) == s.prompt(page, "C")
    assert s.shape(["s"], "I") == s.shape(["s"], "C")
    for form in ("DI", "DC"):
        fields = list(s.shape(["s"], form)["properties"])
        assert fields[:2] == (
            ["inspect", "pick"] if form == "DI" else ["pick", "inspect"]
        )
        assert s.instructions(form).startswith(fields[0])
    with pytest.raises(ValueError):
        s.prompt({"id": "u009"}, "I")


def test_stage_decode_keeps_only_structured_answers():
    names = ["a", "b"]
    jobs = {"j": ["k", "DI"]}
    stage = s.Review(jobs, {"j": "text"}, {"DI": s.shape(names, "DI")})
    x = {
        "inspect": "unknown",
        "pick": "b",
        "wrong": "first",
        "approve": "no",
        "evidence": "count",
    }
    record = stage.decode("j", x)
    assert (
        "evidence" not in record
        and record["ordered"]
        and record["sha"] == s.h.digest(x)
    )
    assert not stage.decode("j", dict(reversed(tuple(x.items()))))["ordered"]
    with pytest.raises(ValueError):
        stage.decode("j", {**x, "pick": "outside"})
    with pytest.raises(ValueError):
        stage.decode("j", {k: v for k, v in x.items() if k != "inspect"})


def test_no_ambiguous_names_or_unbalanced_batches():
    for names in ([], ["unknown"], ["b", "b"]):
        with pytest.raises(ValueError):
            s.shape(names, "I")
    with pytest.raises(ValueError):
        s.order(["a"] * 6)
