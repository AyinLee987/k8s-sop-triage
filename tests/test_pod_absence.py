import json

import pytest

from scripts import pod_absence as p

NAME = "checkoutservice-abcdefgh-12345"


def example(ops):
    trace = []
    time = 0
    for i, (op, gap, obj) in enumerate(ops, 1):
        time += int(gap * 1e9)
        call = {"n": i, "op": op}
        wire = {"command": op.split(), "began": time, "encoded": time + 10}
        if obj is None:
            call.update(
                code=1,
                absent=True,
                detail=f'error (NotFound): pods "{NAME}" not found in namespace "boutique"',
            )
            r = None
        else:
            r = {"args": {"command": op}, "data": obj}
        trace.append((call, wire, r))
        time += 10
    return trace


def pods(name):
    return json.dumps(
        {"kind": "Pod", "metadata": {"name": name, "namespace": "boutique"}}
    )


def event(reason, kind, name=NAME):
    return json.dumps(
        {
            "kind": "Event",
            "metadata": {"namespace": "boutique"},
            "reason": reason,
            "message": "Deleted pod: " + name,
            "involvedObject": {
                "name": name,
                "kind": kind,
                "uid": "present",
                "namespace": "boutique",
            },
        }
    )


def test_no_current_outcome_or_preceding_burst():
    cmd = "logs " + NAME
    ev = event("Killing", "Pod") + "\n" + event("SuccessfulDelete", "ReplicaSet")
    trace = example(
        [
            ("pods", 0, pods("other")),
            ("events", 0.1, ev),
            (cmd, 2, None),
            (cmd, 0.1, None),
            (cmd, 6, None),
        ]
    )
    case = p.predict(trace)
    p.check({"test": case})
    first, second, last = case["logs"]
    assert first["alerts"]["2"] == ["A", "K", "AK", "D"]
    assert first["alerts"]["5"] == []
    assert second["alerts"]["2"] == first["alerts"]["2"]
    assert "R" in second["alerts"]["0"] and "R" in last["alerts"]["5"]
    trace[2] = (trace[2][0], trace[2][1], {"data": "ok"})
    first2, second2, last2 = p.predict(trace)["logs"]
    assert first == first2
    assert second2["alerts"]["0"] == []
    assert last2["alerts"]["5"] == ["R"]


def test_exact_name_must_be_deleted_and_absent():
    cmd = "logs " + NAME
    ev = (
        event("Killing", "Pod")
        + "\n"
        + event("SuccessfulDelete", "ReplicaSet", NAME + "x")
    )
    trace = example(
        [
            ("pods", 0, pods("other")),
            ("events", 0, ev),
            (cmd, 4, None),
            ("pods", 2, pods(NAME)),
            (cmd, 4, None),
        ]
    )
    first, last = p.predict(trace)["logs"]
    assert first["alerts"]["2"] == ["A", "K", "AK"]
    assert not last["alerts"]["2"]
    trace[0][2]["args"]["take"] = 20
    assert p.predict(trace)["logs"][0]["alerts"]["2"] == ["K"]
    trace[0][2]["args"].pop("take")
    trace[0][2]["data"] = pods("other").replace("boutique", "wrong")
    with pytest.raises(ValueError):
        p.predict(trace)


def test_absence_is_exact_operator_detail_only():
    cmd = "logs " + NAME
    call, _, _ = example([(cmd, 0, None)])[0]
    assert p.missing(call, NAME)
    assert not p.missing(call, NAME + "x")
    assert not p.missing(
        {**call, "detail": call["detail"].replace("boutique", "other")}, NAME
    )
    assert not p.missing({**call, "detail": "check pod and container"}, NAME)


def test_bad_cut_overlap_or_lookahead():
    calls = example([("pods", 0, pods("other")), ("logs " + NAME, 1, None)])
    case = p.predict(calls)
    case["logs"][0]["cut"]["2"] = 1
    with pytest.raises(ValueError):
        p.check({"x": case})
    calls[1][1]["began"] = 9
    with pytest.raises(ValueError):
        p.predict(calls)
