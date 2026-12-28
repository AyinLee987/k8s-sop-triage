import copy
import json

import pytest

from experiments.business import recommendation_queue as q


def samples():
    return [json.loads(line) for line in q.SAMPLES.read_bytes().splitlines()]


def test_each_published_schedule_and_observation():
    orig, barrier, pause = [q.verify(group) for group in samples()]
    assert [s["overlap"] for s in (orig, barrier, pause)] == [64] * 3
    assert [s["mismatch"] for s in (orig, barrier, pause)] == [
        ["p25"] * 2,
        ["p30"] * 2,
        ["p33"],
    ]
    for group, target, kind, minimum in (
        (orig, 25, (6, 1), 147000),
        (barrier, 30, (6, 0), 119000),
    ):
        selected = [x for x in group["effects"] if x["target"] == target]
        assert len(selected) == 2
        assert all(
            x["minimum_us"] >= minimum and x["controls"] == [kind] for x in selected
        )
        assert len({x["block"] for x in selected}) == 1


def test_frame_offsets_and_boundaries():
    marks = q.FrameMarks()
    ping = bytes.fromhex("000008060100000000") + b"abcdefgh"
    data = bytes.fromhex("000005000000000001") + b"12345"
    for octet in ping + data + ping:
        marks.feed(bytes([octet]))
    assert q.in_block(marks.frames, 0, len(ping)) == [(6, 1)]
    assert q.in_block(marks.frames, len(data) + len(ping), marks.end) == [(6, 1)]
    assert not q.in_block(marks.frames, 1, len(ping))
    assert not q.in_block(marks.frames, 0, marks.end)
    assert not q.in_block(marks.frames, 0, len(ping) - 1)
    assert not q.in_block(marks.frames, 0, marks.end + 1)


def test_follow_continuation_to_last_header_byte():
    assert q.trailers([[20, 1, 1, 3], [34, 9, 4, 3]]) == {3: 34}
    with pytest.raises(ValueError):
        q.trailers([[20, 1, 1, 3], [34, 9, 4, 5]])


@pytest.mark.parametrize(
    "kind", ["time", "policy", "shift", "flow", "batch", "partial"]
)
def test_tamper_fails_closed(kind):
    original = copy.deepcopy(samples()[0])
    point = original["plan"]["hops"]["local"]
    if kind == "time":
        point["blocks"][66][6] -= 200_000
    elif kind == "policy":
        point["blocks"][66][4] -= 100_000
    elif kind == "shift":
        point["blocks"][66][0] = point["blocks"][65][0]
    elif kind == "flow":
        point["frames"] = [f for f in point["frames"] if f[3] != 103]
    elif kind == "batch":
        original["plan"]["timeline"][25][0] += 10_000
    else:
        point["blocks"][66].pop()
    with pytest.raises(ValueError):
        q.verify(original)


def test_two_waits_count_only_the_disjoint_intervals():
    pause = q.verify(samples()[2])
    (item,) = pause["chained"]
    assert item["contiguous"] and item["target"] == 33
    first, second = item["windows"]
    assert first[-1] <= second[1]
    assert item["total_us"] == 50138
