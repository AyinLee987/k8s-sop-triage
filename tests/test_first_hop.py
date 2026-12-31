from scripts import first_hop as f


def row(t="x", sid="call", p=None, svc="caller", sec=-10, code=500):
    return f.Row(
        t, sid, p, svc, "target/Run", "target", int(sec * f.w.SECOND), f.status(code)
    )


def test_only_completion_boundary_moves_original_voters():
    inputs = {
        "x": [row(), row(sid="child", p="call", svc="target", sec=0)],
        "b": [row("b"), row("b", "child", "call", "target", -61, 0)],
        "c": [row("c", sec=1)],
    }
    x = f.project(inputs, "target", 2, True)
    assert x["absent"] and not x["strict"]
    assert x["windows"]["now"]["missing"] == 2
    assert x["changes"] == {
        "left": {"missing>paired": 1},
        "right": {"missing>paired": 1},
        "all": {"missing>paired": 2},
    }


def test_late_ambiguity_and_sibling_do_not_supply_a_pair():
    a = row()
    b = row(sid="child", p="another", svc="target", code=200)
    g = [a, b, row(sec=5)]
    assert f.decide(g, [a], "target", -60, 0) == "same"
    assert f.decide(g, [a], "target", -60, 30) == "ambiguous"
    assert (
        f.decide([a, b, b._replace(sid="call")], [a], "target", -60, 0) == "ambiguous"
    )


def test_check_every_control_group_and_deduplicate():
    inputs = {"x": [row(), row(sid="b")]}
    for n in range(10):
        t = str(n)
        inputs[t] = [row(t, code=200), row(t, "other", code=0)]
        if n < 8:
            inputs[t].append(row(t, "child", "call", "target", -11, 0))
    x = f.project(inputs, "target", 1, False)
    assert x["strict"] and x["controls"][0]["n"] == 10
    inputs["y"] = [row("y", svc="other")]
    assert not f.project(inputs, "target", 2, False)["strict"]
    inputs["9"] = [row("9", code=None)]
    assert f.project(inputs, "target", 2, False)["controls"][0]["unknown"] == 1


def test_direct_and_retry():
    v = row()
    z = row(sid="child", p="call", svc="target")
    assert f.decide([v, z], [v, z], "target", -60, 0) == "direct"
    assert (
        f.decide([v, z, z._replace(sid="again")], [v], "target", -60, 0) == "ambiguous"
    )
    assert (
        f.decide(
            [v._replace(parent="call")], [v._replace(parent="call")], "target", -60, 0
        )
        == "ambiguous"
    )


def test_arrow_keeps_original_votes():
    import pytest

    pa = pytest.importorskip("pyarrow")
    from scripts import first_hop_verify as other

    raw = [
        row(),
        row(sid="child", p="call", svc="target", sec=0),
        row("t", svc="target"),
    ]
    names = ["target", "caller"]
    data = pa.Table.from_pylist(
        [
            {
                "traceID": r.tid,
                "spanID": r.sid,
                "parentSpanID": r.parent,
                "serviceName": r.service,
                "operationName": r.method,
                "duration": 20,
                "startTime": 500 * 10**6 + r.end - 20,
                "statusCode": 500,
            }
            for r in raw
        ]
    )
    ref = {"rpc": {"pick": "target", "votes": {"target": 2}}}
    x = f.extract(data, names, 500, ref)
    assert x["windows"]["now"]["missing"] == x["windows"]["now"]["direct"] == 1
    assert other.check(data, names, 500, ref, x)
