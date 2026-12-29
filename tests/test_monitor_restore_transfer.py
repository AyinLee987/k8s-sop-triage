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


def test_pilot_results_keep_budget_and_failures_separate():
    rows = t.h.get(t.DOC)
    assert t.h.digest(rows) == t.DIGEST
    out = t.summary(rows)
    assert len(out["primary"]["details"]) == 16
    assert len(out["strict"]["details"]) == 14
    for name, wins in [
        ("FL", 2),
        ("FV", 3),
        ("primary", 5),
        ("strict", 4),
        ("extended", 0),
    ]:
        sub = out[name]
        for a in ("N", "G"):
            assert sub["groups"][a]["damaged"]["exact"] == wins
        assert sub["groups"]["G"]["unchanged"]["calls"] == 0
    for arm, total in (("N", 24), ("G", 9)):
        primary = out["primary"]["groups"][arm]
        assert sum(v["calls"] for v in primary.values()) == total
        assert sum(v["current"] for v in primary.values()) == 16
    assert out["primary"]["groups"]["checkout"]["damaged"]["exact"] == 5
    assert out["primary"]["groups"]["large_feedback"]["damaged"]["exact"] == 4
    extra = out["extended"]["details"]
    assert not extra["FL01-r2"]["reachable"] and extra["FV07-r3"]["reachable"]
    assert (
        extra["FV07-r3"]["G"]["issued"] == extra["FV07-r3"]["N"]["issued"] == [17, 18]
    )
