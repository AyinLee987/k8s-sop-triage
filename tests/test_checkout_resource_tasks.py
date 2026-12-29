"""Only one bucket can differ in a pair of synthetic receipt sessions."""

from copy import deepcopy

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414
from test_checkout_resource_replay import observations as observations  # noqa: PLC0414

from scripts import checkout_resource_tasks as task


def test_completeness_mirroring_and_bucketing(observations):
    cells = task.design()
    assert cells == task.design() and len(cells) == 44
    tasks = task.tasks(observations)
    inverse = {v[:3]: k for k, v in cells.items()}
    for i in range(1, 12):
        for arm in task.ARMS:
            a, b = [inverse[(i, d, arm)] for d in task.ORDERS]
            assert cells[a][3] == cells[b][3][::-1]
            prompt, pages = tasks[a]
            alt, other = tasks[b]
            assert ("≤25毫秒" in prompt) == ("≤25毫秒" in alt) == (arm == "C")
            assert len(pages) == 10
            for k, x, y in zip(cells[a][3], pages, reversed(other), strict=True):
                assert x.translate(str.maketrans("甲乙", "乙甲")) == y
                if k.startswith("orders"):
                    assert "CPU" not in x and len(x.splitlines()) == 15
                else:
                    assert "配额周期增量 80" in x and "限流的周期增量 1" in x
                    assert "80 到 85 秒" in x
            assert not any(
                word in task.h.encode(tasks[a])
                for word in [
                    "注入",
                    "干预",
                    "撤销",
                    "sop-",
                    "stage",
                    "delay",
                    "第1窗",
                    "v1",
                    "usage",
                    "epoch",
                ]
            )


def test_orders_are_after_warmup_and_preserve_unknown(observations):
    w = observations["orders"]["windows"][0]
    side = w["payload"][2][2][1]
    times = task.order_table(w, side)
    assert len(times) == 12
    assert times[0][0] == 1_000_000
    assert times[0][1] == w["payload"][2][2][4]
    assert task.order_text("本路", times).count("｜") == 4 * 13
    assert "｜未定" in task.order_text("本路", [(1, 2, 3, "unknown")] * 12)


def test_criteria_are_not_suppressed_on_missed_target(observations):
    for w in observations["orders"]["windows"]:
        for field in ("before", "after"):
            for k in ("L", "M"):
                entry = w[field]["values"][k]
                entry["le25"] = entry["count"]
                entry["total"] = entry["count"] * 0.01
    assert not task.study.analyze(observations)[-1]["rule"]["passed"]
    assert len(task.tasks(observations)) == 44


def test_invalid_menu_and_empty_denominators(observations):
    cases = task.observations(observations)
    for menu in [task.OPTIONS[:-1], task.OPTIONS[:-1] + task.OPTIONS[:1]]:
        with pytest.raises(ValueError):
            task.task(cases, (1, "AB", "B", menu))
    with pytest.raises(ValueError):
        task.cpu_text("结算", (200, 0, 0), (80, 85))


def test_blind_packet_uses_received_pages_only(observations):
    entries = task.tasks(observations)
    records = {
        k: {
            "prompt": task.h.digest(prompt),
            "menu": task.h.digest(replies),
            "proof": {
                "issue": "",
                "calls": [
                    {"issued": 8, "ok": True, "end": 7},
                    {"issued": 1, "ok": True, "end": 6},
                ],
            },
            "answer": "测试",
        }
        for k, (prompt, replies) in entries.items()
    }
    records["01"]["proof"]["issue"] = "receipts"
    records["02"]["proof"]["calls"][0]["ok"] = False
    records["03"]["proof"]["calls"] = []
    packet = task.review(entries, records)
    assert len(packet["items"]) == 43 and "01" not in packet["items"]
    assert packet["items"]["02"]["pages"] == entries["02"][1][:1]
    assert packet["items"]["03"]["pages"] == []
    prompt, pages = entries["04"]
    assert packet["items"]["04"] == {
        "given": prompt.split(task.TOOLS)[0],
        "text": "测试",
        "pages": [pages[0], pages[7]],
    }
    modified = deepcopy(entries)
    modified["04"][1].reverse()
    with pytest.raises(ValueError):
        task.review(modified, records)
    with pytest.raises(ValueError):
        task.review(entries, {k: v for k, v in records.items() if k != "04"})
