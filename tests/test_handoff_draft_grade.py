"""R250 uses synthetic paper and session records here. No calls leave the test."""

import json

import pytest

from scripts import handoff_draft_grade as g

h = g.h
DRAFT = {
    "object": "adservice",
    "role": "secondary",
    "cause": "切换时广告短暂超时",
    "explains": "只在早期影响页面",
}
NOTE = "先核实拒卡导致的下单失败。"


def fixture(lab):
    roster = []
    for i, case in enumerate(g.CASES):
        scene = lab / f"scene{i}"
        scene.mkdir()
        (scene / "ticket.txt").write_text(f"来自{case}，当期工单。", encoding="utf8")
        seats = {arm: f"private{i}{arm}" for arm in "ABC"}
        for arm, seat in seats.items():
            d = lab / "seats" / seat
            d.mkdir(parents=True)
            if arm == "A":
                (d / "draft.json").write_text("MUST NOT READ")
                continue
            h.put(d / "draft.json", {"time": 12.0, "items": [DRAFT]})
            notes = [
                {"time": 11.99, "note": NOTE},
                {"time": 12.0, "note": "等时说明"},
                {"time": 20.0, "note": "事后线索"},
            ]
            (d / "visible.jsonl").write_text(
                "\n".join(map(h.encode, notes)), encoding="utf8"
            )
            h.put(d / "revisions.json", {"items": ["修订消息"]})
            (d / "answer.md").write_text("最终交卷", encoding="utf8")
        roster.append({"case": case, "slot": scene.name, "cluster": 2, "seats": seats})
    h.put(lab / "roster.json", roster)


def test_only_prior_notes_and_first_list_are_visible(tmp_path):
    fixture(tmp_path)
    stage = g.prepare(tmp_path)
    assert stage.model == "gpt-6.3-astra" and stage.seal()["effort"] == "high"
    assert sorted(stage.jobs.values()) == [
        [s, i] for s in g.identities() for i in (1, 2)
    ]
    assert len(stage.jobs) == 8
    for prompt in stage.prompts.values():
        assert not any(
            v in prompt
            for v in (
                "事后线索",
                "等时说明",
                "修订消息",
                "最终交卷",
                "private",
                "scene",
                "FV08",
                "FV01",
            )
        )
        packet = json.loads(prompt.removeprefix(g.REQUEST))
        assert packet == {
            "ticket": "来自[匿名]，当期工单。",
            "rows": [
                {"source": "note", "index": 1, "note": NOTE},
                {"source": "draft", "index": 1, **DRAFT},
            ],
        }
    d = tmp_path / "seats" / "private0B"
    with (d / "visible.jsonl").open("a", encoding="utf8") as out:
        out.write("\npost-seal malformed")
    assert stage.seal() == g.prepare(tmp_path).seal()


def test_no_seal_is_different_from_an_empty_seal(tmp_path):
    fixture(tmp_path)
    (tmp_path / "seats" / "private0B" / "draft.json").unlink()
    d = tmp_path / "seats" / "private0C"
    (d / "visible.jsonl").unlink()
    (d / "draft.json").write_text('{"time":12.0,"items":[]}')
    sizes, stage = g.setup(tmp_path)
    assert len(stage.jobs) == 6 and list(sizes.values()).count(None) == 1
    empty = [k for k, v in sizes.items() if v == {"note": 0, "draft": 0}]
    assert len(empty) == 1
    assert all(
        stage.decode(k, {"rows": []}) == []
        for k, (s, _) in stage.jobs.items()
        if s in empty
    )


@pytest.mark.parametrize(
    "change", ["label", "secret", "duplicate", "wrong_role", "clock", "seat", "group"]
)
def test_reject_leaks_or_invalid_seal(tmp_path, change):
    fixture(tmp_path)
    folder = tmp_path / "seats" / "private1B"
    row = dict(DRAFT)
    path = folder / "draft.json"
    if change == "duplicate":
        path.write_text('{"time":10,"time":12,"items":[]}')
    elif change == "clock":
        path.write_text('{"time":true,"items":[]}')
    elif change == "group":
        path = tmp_path / "roster.json"
        roster = h.get(path)
        roster[1]["seats"]["C"] = "private1B"
        path.write_text(h.encode(roster), encoding="utf8")
    else:
        field = "role" if change == "wrong_role" else "cause"
        row[field] = {
            "label": "题号FV01",
            "wrong_role": "other",
            "secret": "Bearer abcdefghijklmn",
            "seat": "private0C",
        }[change]
        path.write_text(h.encode({"time": 12, "items": [row]}), encoding="utf8")
    with pytest.raises(ValueError):
        g.prepare(tmp_path)


def answer():
    no = {"code": "N", "refs": []}
    card = {"code": "O", "refs": [{"field": "note", "quote": "拒卡"}]}
    ad = {
        "code": "L",
        "refs": [
            {"field": "object", "quote": "adservice"},
            {"field": "explains", "quote": "早期影响页面"},
        ],
    }
    return {
        "rows": [
            {"source": "note", "index": 1, "ad": no, "catalog": no, "card": card},
            {"source": "draft", "index": 1, "ad": ad, "catalog": no, "card": no},
        ]
    }


def test_anchors_unique_in_the_stated_field_only():
    rows = [
        {"source": "note", "index": 1, "note": NOTE},
        {"source": "draft", "index": 1, **DRAFT},
    ]
    marks = g.inspect(rows, answer())
    assert marks[0]["card"] == ["O", ["note", 3, 5]]
    assert marks[1]["ad"] == ["L", ["object", 0, 9], ["explains", 2, 8]]
    malformed = answer()
    malformed["rows"][0]["card"]["refs"][0]["quote"] = "广告"
    x = g.inspect(rows, malformed)
    assert x[0]["card"] is None and x[1] == marks[1]
    wrong = answer()
    wrong["rows"][0]["index"] = True
    with pytest.raises(ValueError):
        g.inspect(rows, wrong)
    with pytest.raises(ValueError):
        g.inspect(rows, {"rows": answer()["rows"][::-1]})


@pytest.mark.parametrize(
    ("field", "quote"),
    [
        ("note", "广告"),
        ("object", "广告"),
        ("cause", "aaa"),
        ("cause", "广"),
        ("cause", "广告"),
        ("role", "secondary"),
    ],
)
def test_no_ambiguous_or_unbound_citation(field, quote):
    row = {"source": "draft", "index": 1, **DRAFT, "cause": "aaaa广告及广告"}
    with pytest.raises(ValueError):
        g.project(row, {"code": "M", "refs": [{"field": field, "quote": quote}]})


def test_paired_audit_does_not_fill_holes_or_publish_text(tmp_path, monkeypatch):
    fixture(tmp_path)
    stage = g.prepare(tmp_path)
    runs = tmp_path / "runs"

    def fake(d, inputs, args):
        d.mkdir()
        for name, obj in inputs.items():
            h.put(d / (name + ".json"), obj)
        output = answer()
        if d.name == "002":
            output["rows"][1]["ad"]["code"] = "M"
        if d.name == "003":
            output["rows"][0]["card"]["refs"][0]["quote"] = "未绑定"
        if d.name == "004":
            output["rows"] = []
        events = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": h.encode(output)},
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 12,
                    "output_tokens": 5,
                    "cached_input_tokens": 4,
                },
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
                "elapsed": 300 if late else 1,
            },
        )

    monkeypatch.setattr(g.sessions.cli, "_run", fake)
    monkeypatch.setattr(h, "arguments", lambda d, m, r: ["fake", m])
    data = g.execute(tmp_path, runs, run=True)
    monkeypatch.setattr(
        g.sessions.cli, "_run", lambda *a: pytest.fail("unexpected new session")
    )
    assert data == g.execute(tmp_path, runs)
    assert all(
        z not in h.encode(data)
        for z in ("切换", "拒卡", "adservice", "private", "当期工单")
    )
    result = g.summarize(data)
    assert result["invalid_labels"] == 1
    assert result["cost"] == {
        "input": 84,
        "output": 35,
        "cache": 28,
        "timeout": 1,
        "exit": 1,
        "unknown": 1,
        "valid": 6,
        "content": 1,
        "ms": 307000,
    }
    agreement = result["agreement"]
    a, b, c, d = [agreement[stage.jobs[k][0]] for k in ("001", "002", "003", "004")]
    assert a[0]["card"] == d[1]["ad"] == c[0]["card"] == "missing"
    assert c[1]["ad"] == "L"
    assert b[1]["ad"] == "conflict"
    assert b[0]["card"] == "O"
    with pytest.raises(FileExistsError):
        g.execute(tmp_path, runs, run=True)
    (runs / "007" / "events.jsonl").write_bytes(b"modified")
    with pytest.raises(ValueError):
        g.execute(tmp_path, runs)
