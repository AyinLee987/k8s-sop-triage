"""Coverage and response visibility on the transfer pilots."""

from test_monitor_restore import request

from scripts import monitor_restore_transfer as t


def test_same_protocol_new_roster():
    assert t.trial.prepare()[2] == t.trial.LOCK
    jobs, q, k = t.prepare()
    assert k == t.LOCK and len(jobs) == len(q) == 36
    data = t.archive()
    assert len(data) == 18 and sum(len(d["states"]) for d in data.values()) == 619
    assert {c for c, d in data.items() if d["extended"]} == {"FL01-r2", "FV07-r3"}
    assert {c for c, d in data.items() if d["outside"]} == {"FL01-r1", "FL01-r3"}
    for slot, (c, a) in jobs.items():
        assert q[slot] == t.trial.prompt_input(data[c], a)
        assert c not in q[slot]["input"]["prompt"]


def test_extended_reader_not_extended_budget(tmp_path):
    replies = [str(i) for i in range(256)]
    assert request(tmp_path, replies, 8)["content"][0]["text"] == "128"
    assert request(tmp_path, replies, 3)["content"][0]["text"] == "132"
    assert request(tmp_path, replies, 1)["isError"]


def test_feedback_checks_after_each_step():
    for d in t.archive().values():
        assert t.alternative(d) == t.score.rules(d)["large"]
        gated = t.alternative(d, feedback=True)
        assert gated.bit_count() <= 2
        if d["states"][0][1:] == d["states"][-1][1:]:
            assert not gated
        assert t.score.goal(d["states"][gated]) == t.score.goal(
            d["states"][t.alternative(d)]
        )


def test_tie_keeps_issue_order():
    d = {
        "pages": [[0, 0, c, 0, 0, 0, 0, 0, o] for c, o in [(3, 0), (1, 1), (3, 0)]],
        "states": [[0, 0, 0]] * 8,
    }
    assert t.alternative(d) == 5
    assert t.alternative(d, checkout=True) == 3
    assert t.alternative(d, feedback=True) == 0
