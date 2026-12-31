import pytest

from scripts import second_service as s


def test_locked_stages_and_reversal():
    plan = s.verified()
    for stage, arms in s.STAGES.items():
        jobs = list(plan["jobs"][stage].values())
        assert len(jobs) == (36 if stage.startswith("confirm") else 8)
        for k in s.cases(stage):
            codes = [a for name, a in jobs if k == name]
            assert set(codes) == {a + i for a in arms for i in "12"}
            assert [a[0] for a in codes[:2]] == [a[0] for a in codes[2:][::-1]]
        assert set(plan["seals"][stage]["shapes"]) == set(codes)


def test_one_sentence_only():
    origin = s.prior.r.s.ASK + "\n{}"
    out = s.prompts(origin)
    assert out["W"] == origin
    assert out["Q"].replace(s.HINT + "\n", "") == origin
    assert out["R"].replace(s.GRID, s.LIST) == out["Q"]


def test_multiple_with_zero_not_selected():
    data = dict.fromkeys(s.p.inp.NAMES, 0)
    assert s.mark_grid(data, [101])["refs"] == {}
    data.update(frontend=201, cartservice=201)
    assert s.mark_grid(data, [201])["refs"] == {"frontend": 201, "cartservice": 201}
    with pytest.raises(ValueError):
        s.mark_grid(data, [202])
    for v in (False, None, -1, "0"):
        with pytest.raises(ValueError):
            s.mark_grid({**data, "frontend": v}, [201])
    del data["frontend"]
    with pytest.raises(ValueError):
        s.mark_grid(data, [201])
