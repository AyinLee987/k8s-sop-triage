"""R233. Synthetic archives only. Never start Codex or contact a cluster."""

import hashlib
import json

import pytest

from scripts import log_retry_grade as grade

h = grade.h
ANSWER = (
    '判断记录。\n```json\n{"root_causes":[{"role":"primary","cause":"判断记录"}]}\n```'
)


def fixture(lab, *, timeout=(), invalid=()):
    roster = []
    for i, case in enumerate(grade.CASES):
        scene = lab / f"scene{i}"
        scene.mkdir()
        for name, text in {
            "status": "2026-01-01 recovered\n",
            "since": "2026-01-01T10:10:00Z",
            "until": "2026-01-01T10:11:30Z",
            "ticket.txt": "私有工单",
        }.items():
            (scene / name).write_text(text, encoding="utf8")
        ticket = grade.live.old.read_ticket(scene)
        seats = {}
        for arm in grade.ARMS:
            seat = seats[arm] = f"private{i}{arm}"
            d = lab / "seats" / seat
            d.mkdir(parents=True)
            (d / "opened").write_text("1")
            (d / "ticket.sha").write_text(hashlib.sha256(ticket.encode()).hexdigest())
            late = (case, arm) in timeout
            cli = {
                "model": h.EXECUTOR,
                "effort": "high",
                "other": [],
                "submitted": not late,
                "timeout": late,
            }
            h.put(d / "cli.json", cli)
            if not late:
                text = "incomplete" if (case, arm) in invalid else ANSWER
                raw = text.encode("utf8")
                (d / "answer.md").write_bytes(raw)
                (d / "receipt").write_text(hashlib.sha256(raw).hexdigest())
                (d / "end").write_text("721")
        roster.append({"case": case, "slot": scene.name, "cluster": 2, "seats": seats})
    h.put(lab / "roster.json", roster)


def test_same_v4_prompt_twice_without_treatment_or_worker_ids(tmp_path):
    fixture(tmp_path)
    stage = grade.prepare(tmp_path)
    assert stage.model == "gpt-6.3-astra"
    assert stage.schema == grade.live.grade.SHAPE
    assert stage.seal() == grade.prepare(tmp_path).seal()
    assert stage.seal()["effort"] == "high"
    assert len(stage.jobs) == 12
    names = grade.identities()
    assert sorted(stage.jobs.values()) == [[s, n] for s in names for n in (1, 2)]
    for k, (s, _) in stage.jobs.items():
        case, _ = names[s]
        prompt = stage.prompts[k]
        assert prompt == grade.live.grade.prompt(case, ANSWER)
        assert not any(
            word in prompt for word in ("私有工单", "private", case, h.EXECUTOR)
        )


@pytest.mark.parametrize(
    "change",
    [
        "ticket.sha",
        "receipt",
        "end",
        "model",
        "effort",
        "other",
        "status",
        "seat",
        "cluster",
    ],
)
def test_reject_unbound_files_and_changed_authority(tmp_path, change):
    fixture(tmp_path)
    d = tmp_path / "seats" / "private0A"
    if change in ("model", "effort", "other"):
        path = d / "cli.json"
        cli = h.get(path)
        cli[change] = [["shell", "completed", 0]] if change == "other" else "different"
        path.write_text(h.encode(cli), encoding="utf8")
    elif change == "status":
        (tmp_path / "scene1" / "status").write_text("t restoring\n")
    elif change in ("seat", "cluster"):
        path = tmp_path / "roster.json"
        roster = h.get(path)
        if change == "cluster":
            roster[1]["cluster"] = 3
        else:
            roster[0]["seats"]["C"] = "private0A"
        path.write_text(h.encode(roster), encoding="utf8")
    else:
        (d / change).write_text("721.001")
    with pytest.raises(ValueError):
        grade.prepare(tmp_path)


def test_no_valid_submissions_still_count_all_workers(tmp_path):
    fixture(
        tmp_path, timeout=[(case, arm) for case in grade.CASES for arm in grade.ARMS]
    )
    stage = grade.prepare(tmp_path)
    assert stage.jobs == {}
    data = grade.summarize(
        {
            "papers": grade.intake(tmp_path)[0],
            "grade": {},
            "grade_ms": 0,
            "grade_timeout": [],
        }
    )
    assert len(data["timeout"]) == 6
    assert all(
        row["success"] == 0 and row["n"] == 2
        for p in data["reads"]
        for row in p["totals"].values()
    )


def fake_cli(d, inputs, args):
    d.mkdir()
    for k, v in inputs.items():
        h.put(d / (k + ".json"), v)
    packet = json.loads(
        inputs["input"]["prompt"].removeprefix(grade.live.grade.INSTRUCTIONS)
    )
    causes = [
        {
            "target": x,
            "position": "对",
            "mechanism": "对",
            "quote": "判断记录",
            "why": "测试",
        }
        for x in packet["targets"]
    ]
    result = {"causes": causes, "extras": [], "note": ""}
    if d.name == "002":
        result["extras"].append(
            {"target": "x", "kind": "其他", "quote": "判断记录", "why": "测试"}
        )
    if d.name == "003":
        result["causes"][0]["target"] = "wrong target"
    if d.name == "004":
        causes[0].update(position="错", mechanism="-")
    events = [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": h.encode(result)},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 23, "output_tokens": 1, "cached_input_tokens": 3},
        },
    ]
    late = d.name == "001"
    (d / "events.jsonl").write_bytes(
        b"" if late else "\n".join(map(h.encode, events)).encode()
    )
    h.put(
        d / "exit.json",
        {
            "args": h.digest(args),
            "status": "timeout" if late else 0,
            "elapsed": 300 if late else 1.2,
        },
    )


def test_private_replay_masks_answers_and_counts_missing_separately(
    tmp_path, monkeypatch
):
    fixture(tmp_path, timeout=[("FV08", "B")], invalid=[("FL06", "C")])
    stage = grade.prepare(tmp_path)
    assert len(stage.jobs) == 8
    monkeypatch.setattr(h, "arguments", lambda d, m, reader: ["fake", m])
    monkeypatch.setattr(grade.sessions.cli, "_run", fake_cli)
    runs = tmp_path / "runs"
    grade.sessions.execute(stage, runs, run=True)
    monkeypatch.setattr(
        grade.sessions.cli, "_run", lambda *a: pytest.fail("unexpected call")
    )
    data = grade.audit(tmp_path, runs)
    assert "判断记录" not in h.encode(data) and "private" not in h.encode(data)
    out = grade.summarize(data)
    assert out["timeout"] == [["FV08", "B"]] and out["invalid"] == [["FL06", "C"]]
    first, second = out["reads"]
    assert out["cost"]["ms"] == 308400 and out["cost"]["timeout"] == 1
    assert out["cost"]["input"] == 161
    assert first["cases"]["B"]["FV08"]["state"] == "timeout"
    assert first["cases"]["C"]["FL06"]["state"] == "invalid"
    assert {r["state"] for a in first["cases"].values() for r in a.values()} == {
        "timeout",
        "invalid",
        "grade_invalid",
        "grade_timeout",
        "complete",
    }
    assert sum(x["success"] for x in first["totals"].values()) == 0
    assert sum(x["extra"] for x in first["totals"].values()) == 1
    assert sum(x["missed"] for x in first["totals"].values()) == 1
    assert sum(x["strict"] for x in second["totals"].values()) == 4
    assert sum(x["n"] for x in second["totals"].values()) == 6
    data["grade"]["002"]["marks"]["success"] = True
    with pytest.raises(ValueError):
        grade.summarize(data)
    (runs / "002" / "events.jsonl").write_bytes(b"tampered")
    with pytest.raises(ValueError):
        grade.audit(tmp_path, runs)
