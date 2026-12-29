from copy import deepcopy

import pytest

from scripts import cart_probe_handoff as t
from scripts import cart_probe_handoff_eval as e


def page(ready):
    p = {"success": 7, "bucket": True, "failed": 0, "unknown": 0, "slow": 0}
    return {
        "layout": "two_pods",
        "identity_ok": True,
        "window_ok": True,
        "business": {"n": 24, "slow": 24},
        "cart": p,
        "redis": {**p, "slow": 7 if ready else 0},
    }


@pytest.fixture
def study(monkeypatch):
    tasks = [{"page": page(i == 1), "sources": [(i, "B")]} for i in (1, 2)]
    monkeypatch.setattr(t, "batch", lambda: tasks)
    data = []
    for i, job in enumerate(tasks, 1):
        item = {"id": i, "source": [[i, "B"]]}
        p = job["page"]
        for arm in "ABC":
            draft = item["A"]["answer"] if arm == "C" else None
            answer = {**t.rule(p), "reason": "检查"}
            if (arm, i) in {(x, 1) for x in "AB"} | {("C", 2)}:
                answer.update(comparison="unknown")
            if arm == "C":
                answer["first"] = "comparison"
            item[arm] = {
                "input": e.identity(p, draft)[2],
                "seconds": 1,
                "answer": answer,
                "contradiction": False,
            }
        data.append(item)
    return data


def test_strict_review_scoring(study):
    report = e.summarize(study)
    assert report["initial_errors"] == report["localized_and_fixed"] == 1
    assert report["C_lost"] == report["C_fixed"] == report["false_alarm"] == 1
    assert report["B_lost"] == report["B_fixed"] == 0
    assert report["sessions"] == report["seconds"] == 6
    study[0]["C"]["answer"]["first"] = "none"
    assert e.summarize(study)["localized_and_fixed"] == 0
    study[0]["A"]["answer"]["reason"] = "另一份草稿"
    with pytest.raises(ValueError, match="wrong input"):
        e.summarize(study)


def test_published_handoffs_obey_stopping_rule():
    rows = e.h.get(e.FILE)
    summary = e.summarize(rows)
    assert summary["prompts"] == summary["sessions"] == 17
    assert summary["initial_errors"] == 0
    assert summary["action_agreement"] == 15
    assert summary["seconds"] == 156.58


def test_audit_separates_cli_and_decode_and_binds_the_actual_answer(tmp_path):
    p = page(True)
    prompt, shape, key = e.identity(p)
    answer = {**t.rule(p), "reason": "Redis 侧探针较慢"}
    events = [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": e.h.encode(answer)},
        },
        {"type": "turn.completed", "usage": {"input_tokens": 12}},
    ]
    (tmp_path / "events.jsonl").write_text(
        "\n".join(map(e.h.encode, events)), encoding="utf-8"
    )
    e.h.put(
        tmp_path / "input.json",
        {"prompt": prompt, "model": e.h.EXECUTOR, "input_hash": key},
    )
    e.h.put(tmp_path / "schema.json", shape)
    e.h.put(tmp_path / "completed.json", {"elapsed": 1.0})
    entry = {
        "result": answer,
        "usage": {"input_tokens": 12},
        "reads": [],
        "model": e.h.EXECUTOR,
        "input_hash": key,
        "effort": "high",
        "seconds": 1.02,
    }

    def write():
        (tmp_path / "session.json").write_text(e.h.encode(entry), encoding="utf-8")

    write()
    assert e.read_one(tmp_path, p)["seconds"] == 1.0
    entry["seconds"] = 0.9
    write()
    with pytest.raises(ValueError, match="clock"):
        e.read_one(tmp_path, p)
    entry["seconds"] = 1.02
    entry["result"]["comparison"] = "unknown"
    write()
    with pytest.raises(ValueError, match="changed session"):
        e.read_one(tmp_path, p)


def test_stop_after_clean_drafts(study):
    initial = [
        {k: v for k, v in row.items() if k not in "BC"} for row in deepcopy(study)
    ]
    with pytest.raises(ValueError, match="review all"):
        e.summarize(initial)
    initial[0]["A"]["answer"]["comparison"] = "redis_only"
    assert e.summarize(initial)["initial_errors"] == 0
    initial[1]["source"] = [[6, "A"]]
    with pytest.raises(ValueError, match="source"):
        e.summarize(initial)


@pytest.mark.parametrize("replacement", [True, 0, -1, 301, "1", None, float("nan")])
def test_runtime_check(study, replacement):
    study[1]["A"]["seconds"] = replacement
    with pytest.raises(ValueError):
        e.summarize(study)
