"""Synthetic log pairs and blind assignments. No archives or model sessions."""

import json
from itertools import product

import pytest

from scripts import label_handoff_trial as trial
from triage import tool_evidence


def log_pair(cid, pod, length=None):
    args = json.dumps({"pod_name": pod, "namespace": "boutique", "limit": 1})
    call = {"id": cid, "function": {"name": "fetch_pod_logs", "arguments": args}}
    metadata = json.dumps({"tool_name": "fetch_pod_logs", "tool_call_id": cid})
    line = "=" * 80
    header = (
        tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META + metadata
    )
    footer = (
        f"\n{line}\nLOG QUERY METADATA\n{line}\n- Pod: {pod}\n- Namespace: boutique\n"
        f"Total logs found before filtering: 1\nDisplay: Showing 1\n{line}"
    )
    body = f"{header}\n日志来自 {pod}"
    if length is not None:
        body = body.ljust(length - len(footer), "字")
    return call, {"role": "tool", "tool_call_id": cid, "content": body + footer}


def history(*pairs):
    calls, replies = zip(*pairs, strict=True)
    return [{"role": "assistant", "tool_calls": calls}, *reversed(replies)]


@pytest.mark.parametrize("last, replacement", [("a", "b"), ("9", "a")])
def test_change_only_last_character_in_primary_footer(last, replacement):
    pod = "frontend-" + last
    page = log_pair("main", pod)[1]["content"]
    offset = page.index("- Pod: " + pod) + len("- Pod: frontend-")
    changed = trial.change(page)
    assert changed == page[:offset] + replacement + page[offset + 1 :]
    assert trial.values(changed) == (
        (pod, "boutique"),
        ("frontend-" + replacement, "boutique"),
    )


@pytest.mark.parametrize(
    "old, new",
    [
        (tool_evidence._ECHO, ""),
        ("- Namespace: boutique", ""),
        ("- Pod: frontend-a", "- Pod: frontend-a\n- Pod: frontend-b"),
        ("- Pod: frontend-a", "- Pod: frontend-b"),
        ("- Namespace: boutique", "- Namespace: elsewhere"),
        ("frontend-a", "cart-a"),
    ],
)
def test_change_requires_intact_matching_primary(old, new):
    page = log_pair("main", "frontend-a")[1]["content"]
    with pytest.raises(ValueError):
        trial.change(page.replace(old, new))


def test_choose_uses_issue_numbers_including_nonlogs_and_frontend_first():
    other = log_pair("2", "cart-b", 15000)
    front = log_pair("4", "frontend-a", 66000)
    h = history(
        (
            {"id": "1", "function": {"name": "list_pods"}},
            {"role": "tool", "tool_call_id": "1"},
        ),
        other,
        log_pair("3", "frontend-b", 1200),
        front,
        log_pair("5", "frontend-c", 66001),
        log_pair("6", "cart-c", 15001),
        log_pair("7", "frontend-d", 66000),
        log_pair("8", "cart-d", 15000),
    )
    assert trial.choose(h) == ((4, front[1]["content"]), (2, other[1]["content"]))


def test_choose_filters_failed_mismatched_arguments_and_changed_footer():
    valid = log_pair("1", "frontend-a")
    mismatch = log_pair("2", "frontend-b", 1200)
    mismatch[0]["function"]["arguments"] = mismatch[0]["function"]["arguments"].replace(
        '"limit": 1', '"limit": 2'
    )
    changed = log_pair("3", "frontend-c", 1300)
    changed[1]["content"] = trial.change(changed[1]["content"])
    failed = log_pair("4", "frontend-d", 1400)
    failed[1]["status"] = "error"
    assert trial.choose(history(valid, mismatch, changed, failed)) == (
        (1, valid[1]["content"]),
    )


@pytest.fixture
def item():
    return {
        "工单": "命名空间 boutique，监控看到延迟",
        "前班报告": "等待核实",
        "两份回包": [
            log_pair("front", "frontend-a")[1]["content"],
            log_pair("other", "cart-b")[1]["content"],
        ],
    }


def test_fixed_case_order_and_call_positions_exclude_prior_study():
    assert list(trial.SELECTED.items()) == [
        ("FL02-r2", (7, 26)),
        ("FL03-r1", (11, 13)),
        ("FL05-r1", (10, 19)),
        ("FL06-r1", (5, 12)),
        ("FL07-r2", (12, 9)),
        ("FL09-r2", (12, 14)),
        ("FL10-r1", (8, 15)),
    ]
    assert set(trial.SELECTED).isdisjoint(trial.previous.CASES)


def test_materials_rechecks_order_archive_and_ticket_boundaries(monkeypatch, item):
    case = "synthetic"
    front, other = item["两份回包"]
    view = {
        "question": "前言\n" + item["工单"] + "\n\n请排查",
        "report": item["前班报告"],
    }
    raw = [other, front]
    h = history(log_pair("other", "cart-b"), log_pair("front", "frontend-a"))
    monkeypatch.setattr(trial, "SELECTED", {case: (2, 1)})
    monkeypatch.setattr(trial, "load_cases", lambda _: {case: (view, raw)})
    monkeypatch.setattr(trial, "histories", lambda: [(case, h, None)])
    assert trial.materials() == [item]
    with monkeypatch.context() as patch:
        patch.setitem(trial.SELECTED, case, (1, 2))
        with pytest.raises(ValueError, match="position"):
            trial.materials()
    with monkeypatch.context() as patch:
        patch.setitem(view, "question", item["工单"] + "请排查")
        with pytest.raises(ValueError, match="ticket"):
            trial.materials()
    raw[0] += "!"
    with pytest.raises(ValueError, match="archive"):
        trial.materials()


@pytest.mark.parametrize("variant", [False, True])
def test_arms_share_evidence_and_only_c_reports_comparisons(item, variant):
    front, other = item["两份回包"]
    a, b, c = (trial.prompt(item, variant, arm) for arm in "ABC")
    assert item["两份回包"] == [front, other]
    pages = [trial.change(front) if variant else front, other]
    assert a == "\n".join(
        (
            trial.previous.TASK,
            trial.encode({**item, "两份回包": pages}),
            "参考资料",
            trial.previous.NOTES[0],
        )
    )
    prefix = a + "\n按回包顺序摘录\n"
    assert b.startswith(prefix) and c.startswith(prefix)
    sent = {"pod_name": "frontend-a", "namespace": "boutique"}
    footer = {**sent, "pod_name": "frontend-b"} if variant else sent
    cart = {**sent, "pod_name": "cart-b"}
    notes = [
        {"查询回显": sent, "页脚": footer},
        {"查询回显": cart, "页脚": cart},
    ]
    assert json.loads(b[len(prefix) :]) == notes
    for i, row in enumerate(notes):
        row["程序逐字段文字比对"] = {
            "pod_name": "不同" if variant and i == 0 else "相同",
            "namespace": "相同",
        }
    comparison, warning = c[len(prefix) :].split("\n")
    assert json.loads(comparison) == notes
    assert "不能证明是同一运行实例" in warning


@pytest.mark.parametrize("variant, arm", [(1, "A"), (False, "AB"), (True, "D")])
def test_invalid_conditions(item, variant, arm):
    with pytest.raises(ValueError, match="invalid condition"):
        trial.prompt(item, variant, arm)


def test_balanced_independently_shuffled_repetitions_and_blind_permutation():
    jobs = trial.schedule()
    assert jobs == trial.schedule()
    assert len(jobs) == len(set(jobs)) == 84
    expected = list(product(range(7), (False, True), "ABC"))
    blocks = []
    for rep, block in enumerate((jobs[:42], jobs[42:]), 1):
        assert {j[0] for j in block} == {rep}
        order = [j[1:] for j in block]
        assert sorted(order) == expected
        assert order != expected
        blocks.append(order)
    assert blocks[0] != blocks[1]
    slots = trial.blind_slots()
    assert slots == trial.blind_slots()
    assert sorted(slots) == list(range(84))
    assert {jobs[n][0] for n in slots[:42]} == {1, 2}


def test_blind_packets_contain_each_synthetic_answer_once(monkeypatch, item, tmp_path):
    data = [{**item, "前班报告": f"合成报告{i}"} for i in range(7)]
    saved = {}

    def save(path, content, audit):
        assert audit and path.name not in saved
        saved[path.name] = content

    def fake_step(path, text, audit):
        assert audit
        return {"given": path.name, "private": text}

    monkeypatch.setattr(trial, "materials", lambda: data)
    monkeypatch.setattr(trial.previous, "step", fake_step)
    monkeypatch.setattr(trial, "seal", save)
    trial.execute(tmp_path, audit=True)
    prompts = saved["plan.json"]["prompts"]
    assert len(set(prompts[:42])) == 42
    assert sorted(prompts[:42]) == sorted(prompts[42:])
    packets = [saved[f"read-{i}.json"] for i in range(1, 8)]
    assert all(len(packet) == 12 for packet in packets)
    assert [row for packet in packets for row in packet] == [
        {"id": i, "answer": f"slot-{n:02}"}
        for i, n in enumerate(trial.blind_slots(), 1)
    ]
