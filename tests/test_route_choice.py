from scripts import route_choice as t


def test_no_response_or_identity_in_first_view():
    d = t.verified()
    task = t.stage(d["items"], d["first"], d["menus"])
    assert len(task.prompts) == 32
    for j, (k, rep, _) in d["first"].items():
        text = task.prompts[j]
        assert "PING往返毫秒" not in text and "SLOWLOG" not in text
        assert "seq" not in text and "arm" not in text and "此前登记" not in text
        options = d["menus"][k]
        assert options[rep]["X"] == options[str(3 - int(rep))]["Y"]
        assert t.LABEL[options[rep]["X"]] in text
        assert d["items"][k]["core"].keys() == {
            "调用方毫秒",
            "购物车处理毫秒",
            "HMGET往返毫秒",
            "gRPC",
            "HTTP",
        }


def test_review_hides_intent_and_other_reading():
    d = t.verified()
    earlier = {
        (k, r): {
            "check": "path",
            "confirmed": "unknown",
            "excluded": "none",
            "lookup": "X",
        }
        for k, r, _ in d["first"].values()
    }
    task = t.stage(d["items"], d["review"], d["menus"], earlier)
    assert len(task.prompts) == 48
    for j, (k, rep, branch) in task.jobs.items():
        text = task.prompts[j]
        assert "lookup" not in text and '"check":"path"' in text
        assert "可调取" not in text and "SLOWLOG" not in text
        assert text.count("PING往返毫秒") == int(branch != "again")
        if branch != "again":
            assert '"' + t.LABEL[branch] + '往返毫秒"' in text
