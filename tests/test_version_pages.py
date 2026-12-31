import pytest

from scripts import version_pages as v


def test_repeated_objects_and_non_objects_use_distinct_offsets():
    t = '{"results":[[{"k":1},{"k":1}],null]}'
    a, b, c = v.objects(t)
    assert a[1] < b[0] and t[slice(*b[:2])] == '{"k":1}'
    assert c[2] is None


def test_cuts_do_not_reassemble_records_or_borrow_the_other_copy():
    body = "a" * 801 + "b" * 800
    parts = v.inp.shorten(body)
    assert v.intact(parts, body, 0, 800)
    assert v.intact(parts, body, 801, 1601)
    assert not v.intact(parts, body, 1, 801)
    assert not v.intact(parts, body, 799, 802)


def test_alias_order_does_not_require_rs_response():
    service = "frontend"
    pod = "frontend-abcdefgh-12345"
    parent = pod.rsplit("-", 1)[0]
    old = service + "-[ID1]"
    other = "frontend-abcdefgh-00000"
    names = v.Names()
    x = names.rename(pod, old, True)
    y = names.rename(other, old, True)
    z = names.rename(parent, parent, False)
    assert len(x) == len(old) and len(z) == len(parent) and x != y
    assert (
        v.link(x, service, True)
        == v.link(z, service, False)
        == v.link(y, service, True)
        == 1
    )
    assert v.link(old, service, True) == 0 and v.link(z, "adservice", False) == 0
    assert names.rename(pod, old, True) == x
    assert (
        v.link(
            names.rename("frontend-99999999", "frontend-99999999", False),
            service,
            False,
        )
        == 2
    )
    assert (
        v.link(
            names.rename("adservice-88888888", "adservice-88888888", False),
            "adservice",
            False,
        )
        == 1
    )
    assert v.link(parent, service, False) == v.link(pod, service, True)


def test_capacity_and_colliding_offsets_fail_closed():
    names = v.Names()
    for i in range(53):
        key = f"frontend-{i:08d}"
        changed = names.rename(key, key, False)
    assert key == changed
    with pytest.raises(ValueError):
        v.change("abc", [(1, "bc", "a")])
    with pytest.raises(ValueError):
        v.change("abc", [(1, "bc", "xy"), (2, "c", "d")])
    assert v.change("abc", [(1, "b", "w")]) == "awc"


def test_repeated_name_in_nested_field_does_not_move_boundaries():
    text = '{"results":[{"name":"frontend-12345678","x":{"name":"frontend-12345678"}}]}'
    [(a, b, p, name, shown, svc, counts)] = v.version_spans(text, text, {}, ".")
    assert p == text.index(name) and shown == name and a < p < b
    assert svc == "frontend" and counts is None


def test_frozen_rows():
    records = v.verified()
    assert len(records) == 42 and {x["cut"] for x in records.values()} == {8}
    assert sum(len(x["sign"]) for x in records.values()) == 132
    assert [x for r in records.values() for x in r["excluded"]] == [
        [8, "duplicate_query", 2]
    ]
    for kind, n in (("readings", 1015), ("rs", 591)):
        rows = [r for doc in records.values() for r in doc[kind]]
        assert len(rows) == n
        assert all((a is None) == (b is None) and a in {x, None} for x, a, b in rows)
