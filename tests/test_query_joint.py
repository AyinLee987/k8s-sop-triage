"""R420. Bounds are request-level before aggregation to unique traces."""

from scripts import query_joint as j


def row(key, query, wait, finish=1, caller="u"):
    return {
        "trace": key,
        "query": query,
        "difference": wait,
        "finish": finish,
        "caller": caller,
    }


def test_two_separate_requests_on_one_trace_do_not_make_one_joint_slowdown():
    v = j.evaluate(
        [
            row(1, j.LIMIT, 0),
            row(1, 0, j.LIMIT),
            row(2, j.LIMIT, None),
            row(3, 0, None),
        ],
        2,
    )
    assert v["traces"] == {"n": 3, "query": 2, "outer": [1, 3], "both": [0, 1]}
    assert v["requests"]["n"] == 4
    assert v["shuffle"]["changed"] == 1 and set(v["shuffle"]["both"]) == {0, 1}


def test_paired_and_unknown_count_only_once():
    slow = row(1, j.LIMIT, j.LIMIT)
    records = [slow, slow, row(1, j.LIMIT, None)]
    v = j.evaluate(records, 3)
    assert v["traces"]["both"] == [1, 1] and v["requests"]["both"] == [2, 3]
    assert v["shuffle"]["both"] == [1] * 199
    assert not v["shuffle"]["exchangeable"]


def test_never_swaps_across_time_or_caller():
    a = j.LIMIT
    inputs = [
        row(1, a, 0, -1),
        row(2, a, a, -j.WIDTH - 1),
        row(3, a, a, -1, "v"),
        row(4, a, 0, 0),
    ]
    before = j.evaluate(inputs, 10)
    assert before["shuffle"]["blocks"] == 4
    assert before["shuffle"]["changed"] == 0
    assert before["shuffle"]["both"] == [2] * 199
    inputs.append(row(5, 0, a, -j.WIDTH))
    after = j.evaluate(inputs, 10)
    assert after == j.evaluate(inputs, 10)
    assert after["shuffle"]["changed"] == 2 and after["shuffle"]["exchangeable"] == 1
    assert set(after["shuffle"]["both"]) == {2, 3}
