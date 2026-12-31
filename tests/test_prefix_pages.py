import pytest

from scripts import prefix_pages as m


def _page(i, t, parts, state="returned"):
    return {
        "号": i,
        "批": t,
        "状态": state,
        "回包": parts,
        "参数": "productcatalogservice",
    }


def test_no_argument_no_prefix_no_failing_reply_and_no_gluing():
    result = m.scan(
        [
            _page(1, 8, ["frontend"]),
            _page(2, 9, ["cart", "service"]),
            _page(3, 10, ["frontend"], "error"),
            _page(4, 10, ["adservice adservice", "adservice"]),
            _page(5, 11, ["  "]),
        ],
        8,
        m.inp.NAMES,
    )
    assert result == {"returned": 2, "mentions": {"adservice": [[4, 10]]}}


def test_duplicate_or_unknown():
    row = _page(4, 11, ["frontend"])
    with pytest.raises(ValueError):
        m.scan([row], 8, [])
    with pytest.raises(ValueError):
        m.scan([row, row], 8, m.inp.NAMES)


def test_verified_split():
    x = m.verified()
    assert len(x) == 42
    assert sum(v["returned"] for v in m.h.get(m.DOC)["cases"].values()) == 654
    assert all(
        t > 8
        for services in x.values()
        for calls in services.values()
        for _, t in calls
    )
