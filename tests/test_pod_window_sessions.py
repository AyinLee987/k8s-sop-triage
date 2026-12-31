import json

import pytest

from scripts import pod_window_sessions as s


def test_design():
    plan = s.verified()
    assert (
        len(plan["gate"]["covered"]) == 4 and len(plan["gate"]["other_positive"]) == 23
    )
    for k, ids in plan["usable"].items():
        codes = [code for name, code in plan["jobs"].values() if name == k]
        assert [v[0] for v in codes[:3]] == [v[0] for v in codes[3:][::-1]]
        assert (
            ids["P"] == ids["W"]
            and set(ids["L"]) < set(ids["W"])
            and max(ids["L"]) < 201
        )


def test_paired():
    rows = [
        {"service": s.p.inp.NAMES[i], "hits": a, "periods": b}
        for i, (a, b) in enumerate(((1, 300), (0, 23), (None, None)))
    ]
    original = s.r.s.ASK + "\n" + s.p.NOTE + "\n{}"

    def view(arm):
        return json.loads(s.supplement(original, rows, arm).rsplit("\n", 1)[1])[
            "Pod附表"
        ]

    a, b = view("P"), view("W")
    assert [x["有效读数"] for x in a] == [True, True, False]
    assert [x["被限周期"] for x in b] == [1, 0, None]
    assert a == [{**x, "被限周期": None, "统计周期": None} for x in b]
    with pytest.raises(ValueError):
        view("L")


@pytest.mark.parametrize(
    "change", [{"hits": 0}, {"periods": None, "hits": None}, {"bound": False}]
)
def test_skip_if_any_target_unknown(change):
    data = s.source.verified()
    labels = s.r.s.labels(data)
    (k, name), *_ = s.gate(data, labels)["covered"]
    next(x for x in data[k]["rows"] if x["service"] == name).update(change)
    assert not s.gate(data, labels)["proceed"]
