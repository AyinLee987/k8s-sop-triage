import json

from scripts import registration_order as p


def test_display_order_only():
    before = (
        p.t.ASK
        + "\n"
        + p.h.encode(
            {
                "候选": ["x", "y"],
                "第一次登记": {"service": "x", "dispatch": "send"},
                "第二次登记": {"service": "y", "dispatch": "hold"},
            }
        )
    )
    after, names = p.transpose(before)
    assert names == ["x", "y"]
    assert after.startswith(p.t.ASK + "\n")
    assert list(json.loads(after.split("\n")[-1]))[-2:] == ["第二次登记", "第一次登记"]
    assert json.loads(after.split("\n")[-1]) == json.loads(before.split("\n")[-1])


def test_all_locked_pairs_and_repeats():
    lock = p.verified()
    jobs = [name for name, a in lock["jobs"].values() if a == "J"]
    assert len(jobs) == len(set(jobs)) == 68
    for k in lock["registrations"]:
        seq = [name[-2:] for name in jobs if name[:-2] == k]
        assert seq in [["A1", "B1", "B2", "A2"], ["B1", "A1", "A2", "B2"]]
    assert sum(name.endswith("A1") for name in jobs[::2]) == 9
