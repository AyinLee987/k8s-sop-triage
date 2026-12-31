from scripts import trace_erasure_result as r


def reply(service="new", send=True):
    return {"service": service, "dispatch": "send" if send else "hold"}


def example():
    return {
        a: [reply() if a in "FPC" else reply("old") for _ in range(2)] for a in r.t.ARMS
    }


def test_hold_is_not_an_incorrect_service():
    v = example()
    x = r.compare("old", "new", v)
    assert x["dependent"] and x["sufficient"] and x["service_loss"]
    v["D"] = [reply(send=False)] * 2
    x = r.compare("old", "new", v)
    assert x["dependent"] and not x["service_loss"]
    assert not r.compare("new", "new", v)["dependent"]


def test_failure_does_not_trigger_single_deletions():
    for k in "FCDN":
        v = example()
        v[k][0] = None
        x = r.compare("old", "new", v)
        assert not x["complete"] and not x["dependent"]
    v = example()
    v["P"][1] = None
    x = r.compare("old", "new", v)
    assert not x["sufficient"]
    v = example()
    v["N"] = [reply()] * 2
    x = r.compare("old", "new", v)
    assert not x["dependent"] and not x["sufficient"]


def test_conditional_patterns():
    ok = [reply()] * 2
    bad = [reply("other")] * 2
    for a, b, expected in (
        (ok, ok, "substitutable"),
        (bad, bad, "both_needed"),
        (bad, ok, "first_needed"),
        (ok, bad, "second_needed"),
        ([ok[0], bad[0]], ok, "unstable"),
        ([None, None], ok, "missing"),
    ):
        assert r.compare("old", "new", {"A": a, "B": b})["pattern"] == expected


def test_harm_preserved_even_if_other_repeat_correct():
    counts = r.metrics(
        {"x": {"label": "new", "first": "new"}},
        {"x": {"F": [reply(), reply("other")]}},
        "F",
    )
    assert counts["old_right"]["correct"] == counts["old_right"]["wrong"] == 1
    assert not counts["old_right"]["stable"]
