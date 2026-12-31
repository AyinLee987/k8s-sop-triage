from scripts import request_lookup as task
from scripts import request_template as run


def test_control_pairs():
    assert len(set(map(tuple, task.order()))) == 20
    for s in task.SCENES:
        a, b, e, c = [task.build(s, arm) for arm in task.ARMS]
        assert a["goal"] == b["goal"] == e["goal"] == c["goal"]
        lists = [d["lookup"].pop("ticket") for d in (a, b, e, c)]
        assert a == b == e == c
        assert lists[1] == lists[0] + [task.NOTE]
        assert lists[3] == lists[1] + lists[2][1:]
        assert lists[2] == lists[0] + [lists[3][-1]]
        for n in a["absent"]:
            assert n in lists[3][-1]


def test_every_answer_requires_the_correct_read():
    for s in task.SCENES:
        sample = task.build(s, "C")
        data = sample["lookup"]
        goal = sample["goal"]
        assert goal["code"] not in task.h.encode(data["ticket"])
        if s != "unretained":
            assert goal["code"] not in task.bridge.TASK
        matches = [name for name, text in data.items() if goal["code"] in str(text)]
        target = goal["pod"]
        if s == "unretained":
            assert not matches
        elif s in ("gone", "reused"):
            assert matches == ["archive " + goal["request"]]
        else:
            assert matches == [goal["source"] + " " + target]
        assert (target in sample["absent"]) == (s in ("gone", "unretained"))
        assert len(sample["absent"]) in (3, 4)
        for cmd, page in data.items():
            assert task.bridge.reply(data, "inspect", {"command": cmd}) == page


def test_unlisted_log_no_data_replies_and_invalid_commands():
    data = task.build("gone", "E")
    pod = data["goal"]["pod"]

    def reply(cmd):
        return task.bridge.reply(data["lookup"], "inspect", {"command": cmd})

    assert "not found" in reply("current " + pod)[0]
    assert "not found" in reply("previous " + pod)[0]
    assert "no matching" in reply("archive another")[0]
    assert not reply("current") and not reply("exec whoami")
    assert not task.bridge.reply(data["lookup"], "other", {"command": "ticket"})


def test_frozen_input():
    lock = run.verified()
    assert lock["model"] == "gpt-6.2-sol" and lock["effort"] == "high"
    assert len({j["page"] for j in lock["jobs"]}) == 5
    assert len({j["hash"] for j in lock["jobs"]}) == 20
