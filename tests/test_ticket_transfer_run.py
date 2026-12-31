import json

from scripts import ticket_transfer_run as t


def test_frozen_inputs():
    f = t.stage()
    assert (
        f.seal()["sign"]
        == "db6aed7a5f6acba0f7483d6a897a1dc49271402f3dfa6230c21966a3d0a71f13"
    )
    assert len(f.jobs) == 12
    for j, (k,) in f.jobs.items():
        assert "在线购票系统" in f.prompts[j]
        assert k not in f.prompts[j]
        assert "回包" not in f.prompts[j]
        assert "trace" not in f.prompts[j]


def test_branches_share_original():
    raw = {
        (k,): {
            "service": p["services"][0],
            "dispatch": "hold",
            "evidence": "check",
            "read": "yes",
            "priority": 77,
        }
        for k, p in t.pages().items()
    }
    raw.pop(("t005",))
    review = t.stage(raw)
    assert len(review.jobs) == 22
    for j, (k, b) in review.jobs.items():
        d = json.loads(review.prompts[j].splitlines()[-1])
        assert d["首次登记"] == raw[k,]
        assert d["回包"] == (t.pages()[k]["trace"] if b == "extra" else [])
        assert k != "t005" and "trace" not in d["工单"]
