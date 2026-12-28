"""Synthetic source material and CLI receipts only. No live agent or archive access."""

import random
from pathlib import Path

import pytest

from scripts import catalog_recheck_trial as trial
from scripts import harness_session as session

MARKER = "[Recv ListRecommendations] product_ids="
PAGES = ((7, 12), (5, 7), (7, 16), (5, 18))
ANSWER = {"confirmed": [], "follow_up": [], "correction": "无需改正"}
CAUSE = {"service": "frontend", "mechanism": "cpu", "basis": "sample"}
CHECK = {"service": "cartservice", "question": "unclear", "observation": "trace"}


@pytest.fixture(autouse=True)
def archive(monkeypatch):
    def event(n, pod):
        return {
            "issued": n,
            "tool": "fetch_pod_logs",
            "arguments": trial.encode({"pod_name": pod}),
        }

    cases = {}
    for i, (case, (front, rec)) in enumerate(zip(trial.CASES, PAGES, strict=True)):
        events = [event(n, "other-x") for n in range(1, rec + 2)]
        pages = ["hidden"] * len(events)
        events[0] = {"issued": 1, "tool": "fetch_skill", "arguments": "ignored"}
        events[1] = event(2, "recommendationservice-old")
        pages[1] = MARKER * 19
        events[front - 1] = event(front, "frontend-a")
        pages[front - 1] = f"front-{i}"
        events[front] = event(front + 1, "frontend-b")
        events[rec - 1] = event(rec, "recommendationservice-a")
        pages[rec - 1] = f"rec-{i}" + MARKER * 20
        events[rec] = event(rec + 1, "recommendationservice-b")
        pages[rec] = "hidden" + MARKER * 21
        cases[case] = (
            {
                "question": f"hidden {case}\n命名空间 boutique 监控看到样本{i}\n\n请排查 hidden",
                "report": {"body": f"report-{i}", "alternatives": ["unknown"]},
                "events": events,
                "grades_final": "hidden",
            },
            pages,
        )

    def load(selected):
        assert selected == ("FL04-r2", "FL04-r3", "FL09-r1", "FL02-r1")
        return cases

    monkeypatch.setattr(trial, "load_cases", load)
    monkeypatch.setattr(trial, "call", lambda *a, **kw: pytest.fail("unexpected model call"))
    return cases


def test_prompts_only_append_one_note_to_identical_isolated_evidence():
    assert trial.PAGES == PAGES
    assert trial.ARMS == "ABCD" and len(trial.NOTES) == 4
    for i, record in enumerate(trial.inputs()):
        assert record == {
            "工单": f"命名空间 boutique 监控看到样本{i}",
            "前班报告": {"body": f"report-{i}", "alternatives": ["unknown"]},
            "两份回包": [f"front-{i}", f"rec-{i}" + MARKER * 20],
        }
        expected = trial.TASK + "\n" + trial.encode(record) + "\n参考资料"
        for arm, note in zip("ABCD", trial.NOTES, strict=True):
            expected += "\n" + note
            assert trial.prompt(record, arm) == expected
            assert "hidden" not in expected
            assert all(case not in expected for case in trial.CASES)


@pytest.mark.parametrize("fault", ["monitor", "instruction", "namespace", "earlier", "sparse"])
def test_ticket_and_page_drift_stop_before_execution(archive, fault):
    view, receipts = archive[trial.CASES[0]]
    if fault == "earlier":
        receipts[1] = MARKER * 20
    elif fault == "sparse":
        receipts[PAGES[0][1] - 1] = MARKER * 19
    else:
        view["question"] = {
            "monitor": "命名空间 boutique",
            "instruction": "命名空间 boutique 监控看到异常，请排查",
            "namespace": "监控看到异常",
        }[fault]
    with pytest.raises(ValueError):
        trial.inputs()


@pytest.mark.parametrize("label", ["FL04-r2", "grades_final", "kubeconfig=fake"])
def test_block_labels_even_inside_retained_report(label):
    item = trial.inputs()[0]
    item["前班报告"]["body"] = label
    with pytest.raises(ValueError, match="blocked"):
        trial.prompt(item, "A")


def test_three_balanced_rounds_in_frozen_order():
    rng = random.Random(2026122840)
    order = []
    for rep in (1, 2, 3):
        jobs = [(rep, i, arm) for i in range(4) for arm in "ABCD"]
        rng.shuffle(jobs)
        order.extend(jobs)
    assert trial.schedule() == trial.schedule() == order
    assert len(set(order)) == 48


def test_valid_allows_abstention_and_two_next_checks():
    assert trial.valid(ANSWER)
    for kind in ("cpu", "memory", "network", "config", "app", "other"):
        assert trial.valid(
            ANSWER | {"confirmed": [CAUSE | {"mechanism": kind}], "follow_up": [CHECK, CHECK]}
        )


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 0},
        {"correction": " \n"},
        {"correction": False},
        {"confirmed": {}},
        {"confirmed": [None]},
        {"confirmed": [CAUSE | {"mechanism": "unknown"}]},
        {"confirmed": [CAUSE | {"basis": " "}]},
        {"confirmed": [CAUSE | {"service": 123}]},
        {"follow_up": [CHECK] * 3},
        {"follow_up": [CHECK | {"extra": "x"}]},
        {"follow_up": [{"service": "missing"}]},
        {"follow_up": [CHECK | {"question": False}]},
    ],
)
def test_invalid_answers_cannot_be_counted(change):
    assert not trial.valid(ANSWER | change)
    assert not trial.valid(None)
    assert not trial.valid({"confirmed": [], "follow_up": []})


def synthetic_call(folder, text, shape, *, fixed_read):
    """Write the minimal receipts consumed by the real offline verifier."""
    assert fixed_read and shape == trial.SHAPE
    folder.mkdir()
    key = trial.digest([session.EXECUTOR, text, shape, None])
    answer = ANSWER | {"correction": folder.name}
    if folder.name == "slot-00":
        answer["correction"] = ""
    usage = {"input_tokens": 11, "output_tokens": 2}
    item = {"type": "agent_message", "text": trial.encode(answer)}
    if folder.name == "slot-01":
        item = {"type": "tool_call"}
    events = [{"type": "item.completed", "item": item}, {"type": "turn.completed", "usage": usage}]
    (folder / "events.jsonl").write_text("\n".join(map(trial.encode, events)), encoding="utf8")
    identity = {"model": session.EXECUTOR, "input_hash": key}
    session.put(folder / "input.json", identity | {"prompt": text})
    session.put(folder / "schema.json", shape)
    session.put(folder / "completed.json", {})
    if item["type"] == "tool_call":
        raise ValueError("unexpected tool")
    session.put(
        folder / "session.json",
        identity
        | {
            "effort": "high",
            "usage": usage,
            "reads": [],
            "seconds": 1,
            "result": answer,
        },
    )


def test_offline_audit_refuses_missing_plan_without_creating_it(tmp_path):
    root = tmp_path / "missing"
    with pytest.raises(ValueError, match="incomplete stage"):
        trial.execute(root)
    assert not root.exists()


def test_replay_verifies_receipts_and_locks_order_prompts_rounds_and_blinding(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(trial, "call", synthetic_call)
        rows = trial.execute(tmp_path, audit=False)
    assert len(rows) == 48
    assert [i for i, row in enumerate(rows) if row["given"] is None] == [0, 1]
    assert all(row["usage"]["tokens"] == 13 for row in rows)
    records = trial.inputs()
    order = trial.schedule()
    assert session.get(tmp_path / "plan.json") == {
        "jobs": [list(job) for job in order],
        "shape": trial.SHAPE,
        "prompts": [trial.digest(trial.prompt(records[i], arm)) for _, i, arm in order],
        "code": trial.digest(Path(trial.__file__).read_text(encoding="utf8")),
    }
    for n in range(3):
        assert session.get(tmp_path / f"round-{n + 1}.json") == rows[n * 16 : n * 16 + 16]
    slots = list(range(48))
    random.Random(2026122841).shuffle(slots)
    assert session.get(tmp_path / "blind.json") == [
        {"id": j, "answer": rows[slot]["given"]} for j, slot in enumerate(slots, 1)
    ]
    assert trial.execute(tmp_path) == rows
    assert trial.execute(tmp_path, audit=False) == rows  # Don't resample invalid completed slots.
    for name in ("plan.json", "round-2.json", "blind.json"):
        file = tmp_path / name
        original = file.read_bytes()
        file.write_bytes(b"{}")
        with pytest.raises(ValueError, match="frozen plan mismatch"):
            trial.execute(tmp_path)
        file.write_bytes(original)
    file = tmp_path / "slot-02" / "session.json"
    file.write_text(trial.encode(session.get(file) | {"result": ANSWER}), encoding="utf8")
    with pytest.raises(ValueError, match="disagrees with CLI"):
        trial.execute(tmp_path)
