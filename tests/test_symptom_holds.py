"""A hold preserves an existing secondary until review. It cannot introduce one."""

import pytest

from scripts import symptom_holds as h


def revision(name, count, revision, cpu):
    return {
        "name": name,
        "replicas": count,
        "revision": revision,
        "containers": [{"name": "server", "cpu": cpu}],
    }


def test_no_lookahead_and_no_pod_inference():
    old = revision("shop-aaaaaaaaa", 0, 3, "300m")
    new = revision("shop-bbbbbbbbb", 1, 4, "30m")
    versions = [([1, 1, 2], [old]), ([4, 3, 4], [new])]
    readings = [([2, 2, 3], "shop-bbbbbbbbb-abcde", 2, 9, 20)]
    assert h.prefix(versions, readings, 2, "shop") == {}
    assert h.prefix(versions, readings, 3, "shop") == {"metric": 3}
    assert h.prefix(versions, readings, 4, "shop") == {
        "metric": 3,
        "named": 4,
        "both": 4,
    }
    other = [([2, 2, 3], "shop-aaaaaaaaa-abcde", 2, 9, 20)]
    assert h.prefix(versions, other, 4, "shop") == {"metric": 3, "named": 4}
    new["containers"][0]["name"] = "other"
    assert h.prefix(versions, readings, 4, "shop") == {"metric": 3}


def test_preserve_only_requested_actions_and_noop_for_errors():
    at = {2: {"named": 4}, 3: {"named": None}}
    assert h.hold([2, 3], "named", at) == ([3], [2])
    assert h.hold([3], "named", at) == ([3], [])
    assert h.hold([], "named", at) == ([], [])
    assert h.hold(None, "named", at) == (None, [])
    assert h.hold([2], "off", at) == ([2], [])
    with pytest.raises(ValueError):
        h.hold([2], "unbounded", at)


def test_quota_checks_are_not_treated_as_automatic_corrections():
    result = h.check()
    for arm in ("Q1", "Q2"):
        x = result["pilot"][arm]
        assert x["named"]["hold"] == {"real": ["12"], "early": [], "other": []}
        assert x["named"]["reviews"] == 1
        assert x["named"]["original_left"]["lost"] == []
        assert x["named"]["grades"] == x["off"]["grades"]
        assert x["metric"]["hold"]["early"] == ["02", "03", "06"]
        assert result["formal"][arm]["metric"]["hold"]["early"] == ["15"]
    assert result["pilot"]["A1"]["metric"]["grades"][0]["success"]["missing"] == [
        "FV08-r2"
    ]
