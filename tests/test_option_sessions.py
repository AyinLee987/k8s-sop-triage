from collections import Counter

import pytest

from scripts import option_sessions as a


def test_pair_differs_only_in_field_order():
    pages = a.s.inputs()
    task = a.pair(pages, {(k, "extra"): "same inputs for " + k for k in pages})
    assert len(task.jobs) == 180
    counts = Counter()
    for i in range(1, 181, 2):
        x, y = f"{i:03}", f"{i + 1:03}"
        k, u = task.jobs[x]
        lkey, v = task.jobs[y]
        assert k == lkey
        counts[u, v] += 1
        assert task.prompts[x] == task.prompts[y]
    assert counts == {("S", "E"): 45, ("E", "S"): 45}
    for shape in task.schemas.values():
        assert list(shape["properties"]) == shape["required"]
    assert task.schemas["E"]["properties"] == task.schemas["S"]["properties"]
    assert task.schemas["E"]["required"] == ["evidence", "dispatch", "service"]
    assert task.seal()["shapes"]["E"] != task.seal()["shapes"]["S"]


def test_audit_does_not_discard_out_of_order_data(tmp_path):
    x = {"service": "abc", "dispatch": "hold", "evidence": "not enough observations"}
    forms = a.formats(["abc", "xyz"])
    assert a.mark(x, forms["S"])["order"]
    assert not a.mark(x, forms["E"])["order"]
    assert a.mark(x, forms["E"])["service"] == "abc"
    assert a.mark(dict(reversed(x.items())), forms["E"])["order"]
    a.h.put(tmp_path / "schema.json", forms["S"])
    a.exact(tmp_path, forms["S"])
    with pytest.raises(ValueError):
        a.exact(tmp_path, forms["E"])


@pytest.mark.parametrize("value", [[], ["svc"], ["b", "a"], ["a", "b", "b"]])
def test_unmatched_inventory(value):
    with pytest.raises(ValueError):
        a.consent(value, a.formats(["a", "b"])["S"])


def test_invalid_service_not_a_vote():
    fmt = a.formats(["a", "b"])["S"]
    with pytest.raises(ValueError):
        a.mark(
            {"service": "unlisted", "dispatch": "send", "evidence": "check this"}, fmt
        )
