"""Fork only observed drafts and never reveal future counters to the earlier reader."""

import pytest

from scripts import readiness_handoff as t


def trial(stage, first):
    return {
        k: {
            "marks": {
                "health": -1,
                "connect": -1,
                "business": -1,
                "why": "材料未定" + k,
                **({"first": 1} if first else {}),
            },
            "issue": "",
        }
        for k in stage.jobs
    }


def test_window_pages():
    cases = t.archive()
    assert (
        t.h.digest(cases)
        == "29a5534c155445d30b9cf12869fea7d76907027de90aa1b548f77f7a330bccdf"
    )
    root = t.prepare()
    assert root.seal() == {
        "sign": "a5c9a2ff5cfc009070fdb163679b99cd1052edfe0565da163370ca3c64dba410",
        "shape": "88cdf03a250acfb66f38a0de4e4d95b6851659968f18bd623ac50c61a2125e3f",
        "model": "gpt-6.2-sol",
        "effort": "high",
    }
    one = trial(root, True)
    mid = t.prepare([one])
    two = trial(mid, False)
    last = t.prepare([one, two])
    assert [len(stage.jobs) for stage in (root, mid, last)] == [8, 16, 16]
    for stage in root, mid, last:
        for k, (i, m, order) in stage.jobs.items():
            msg = stage.prompts[k]
            c = cases[i]
            assert (t.page(c, "E") in msg) == ("E" in order)
            assert (t.page(c, "R") in msg) == ("R" in order)
            assert ("26000" in msg) == ("R" in order)
            assert msg.count("材料未定") == len(order)
            assert f"1 {t.LABELS[m[0]]}" in msg
            if len(order) == 2:
                assert msg.index(t.page(c, order[0])) < msg.index(t.page(c, order[1]))
                prev = next(k for k, v in mid.jobs.items() if v == [i, m, order[0]])
                assert t.h.encode(two[prev]["marks"]) in msg
    assert cases[3]["end"][-2:] == cases[4]["end"][-2:] == [2, 2]
    assert cases[3]["increments"] != cases[4]["increments"]


def test_no_imputed_history():
    root = t.prepare()
    one = trial(root, True)
    one["001"] = {"marks": None, "issue": "exit"}
    mid = t.prepare([one])
    assert len(mid.jobs) == 14
    two = trial(mid, False)
    two["005"] = {"marks": None, "issue": "answer"}
    assert len(t.prepare([one, two]).jobs) == 13
    one["002"]["marks"]["first"] = True
    with pytest.raises(ValueError):
        t.prepare([one])
