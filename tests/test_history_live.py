import pytest

from scripts import history_live as live
from scripts.holmes_pilot import FORMAT_V4

h = live.h


def paper(secondary=True):
    rows = [{"role": "primary", "object": "demo", "cause": "primary"}]
    if secondary:
        rows.append(
            {"role": "secondary", "object": "demo", "cause": "只在旧窗口出现的现象"}
        )
    return {
        "state": "complete",
        "body": "正文曾称它为次因并且介绍背景。",
        "list": rows,
        "ticket": "工单\n" + FORMAT_V4,
        "answer": "正文曾称它为次因并且介绍背景。\n```json\n"
        + h.encode({"root_causes": rows})
        + "\n```",
    }


def test_all_stages_no_cues():
    ids = live.identities()
    papers = {s: paper(s == "001") for s in ids}
    review = live.initial(papers)
    assert len(review.jobs) == 4
    assert review.model == h.EDITOR
    assert len(review.seal()["sign"]) == 64
    for k, (s, a, r) in review.jobs.items():
        assert (a, r) == ("open", 1)
        assert review.prompts[k] == live.review.prompt(papers[s], "open")
        assert review.decode(k, {"alerts": []}) == []
        assert all(name not in review.prompts[k] for name in ids[s])
    cues = {s: [] for s in ids}
    worker = live.editing(papers, cues)
    assert worker.jobs == {"001": ["001", "A", 1]}
    assert worker.model == h.EXECUTOR
    move = worker.decode("001", {"move": [2]})
    with pytest.raises(ValueError):
        worker.decode("001", {"move": [1]})
    routes = live.decisions(
        {s: live.edit.secondaries(p) for s, p in papers.items()}, cues, {"001": move}
    )
    assert routes["001"] == {"O": [], "A": [2], "D": [2], "E": []}
    grade = live.grading(papers, routes)
    assert grade.model == h.EDITOR and len(grade.jobs) == 10
    assert len(set(grade.prompts.values())) <= 5
    assert all(all(m not in v for m in live.MODELS) for v in grade.prompts.values())


@pytest.mark.parametrize(
    "parts,arm,direct",
    [(["body"], "D", []), (["list"], "C", [2]), (["body", "list"], "D", [2])],
)
def test_cue_lanes(parts, arm, direct):
    cues = {
        "k": [
            {
                "section": p,
                "index": 0 if p == "body" else 2,
                "quote": "文中连续一段话",
                "why": "理由",
            }
            for p in parts
        ]
    }
    stage = live.editing({"k": paper()}, cues)
    assert sorted(v[1] for v in stage.jobs.values()) == ["A", arm]
    routes = live.decisions(
        {"k": [2]},
        cues,
        {k: ([2] if a == "A" else []) for k, (_, a, _) in stage.jobs.items()},
    )
    assert routes["k"] == {"O": [], "A": [2], "D": [], "E": direct}
    assert len(live.grade_jobs(routes)) == 4


def test_malformed_and_timeout():
    papers = {
        "001": {"state": "timeout"},
        "002": {"state": "unstructured", "answer": "no list"},
    }
    cues = {s: [] for s in papers}
    assert not live.initial(papers).jobs
    assert not live.editing(papers, cues).jobs
    routes = live.decisions({s: [] for s in papers}, cues, {})
    g = live.grading(papers, routes)
    assert list(g.jobs.values()) == [["002", [], 1], ["002", [], 2]]


def test_reject_unbound_candidate():
    with pytest.raises(ValueError):
        live.decisions(
            {"k": [2]}, {"k": [{"section": "list", "index": 1}]}, {"001": [], "002": []}
        )


def test_project_only_exact_cues(tmp_path):
    import hashlib

    papers = {"s": paper()}
    stage = live.initial(papers)
    out = {
        "alerts": [
            {
                "section": "list",
                "index": 2,
                "quote": "只在旧窗口出现的现象",
                "why": "依据",
                "phenomenon": "现象",
            },
            {
                "section": "body",
                "index": 0,
                "quote": "并未出现的句子而且超长",
                "why": "依据",
                "phenomenon": "其他",
            },
        ]
    }
    log = [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": h.encode(out)},
        },
        {"type": "turn.completed", "usage": {}},
    ]
    raw = "\n".join(map(h.encode, log)).encode()
    folder = tmp_path / "001"
    folder.mkdir()
    (folder / "events.jsonl").write_bytes(raw)
    record = {
        "001": {
            "issue": "",
            "sha": hashlib.sha256(raw).hexdigest(),
            "marks": stage.decode("001", out),
        }
    }
    cues = live.read_cues(papers, stage, tmp_path, record)
    assert [x["index"] for x in cues["s"]] == [2]
    assert set(cues["s"][0]) == {"section", "index", "quote", "why"}
    record["001"]["sha"] = "0" * 64
    with pytest.raises(ValueError):
        live.read_cues(papers, stage, tmp_path, record)


def test_replay_cannot_start_call(tmp_path, monkeypatch):
    from scripts import history_live_sessions as sessions

    empty = live.initial({"001": {"state": "timeout"}})

    def disallow(*args, **kwargs):
        raise AssertionError("unexpected experiment call")

    monkeypatch.setattr(sessions.cli, "_run", disallow)
    folder = tmp_path / "replay"
    with pytest.raises(FileNotFoundError):
        sessions.execute(empty, folder)
    assert not folder.exists()
    assert sessions.execute(empty, folder, True) == {}
    assert sessions.execute(empty, folder, False) == {}
    stage = live.initial({"001": paper()})
    with pytest.raises(ValueError):
        sessions.execute(stage, folder, True)


def test_late_checksum_rejects_rerun(tmp_path, monkeypatch):
    from scripts import history_live_sessions as sessions

    records = []

    def fake(d, inputs, args):
        records.append(d)
        d.mkdir()
        for k, v in inputs.items():
            h.put(d / (k + ".json"), v)
        (d / "events.jsonl").write_bytes(b"")
        h.put(
            d / "exit.json",
            {"args": h.digest(args), "status": "timeout", "elapsed": 300},
        )

    monkeypatch.setattr(sessions.cli, "_run", fake)
    monkeypatch.setattr(h, "arguments", lambda d, model, reader: ["test", model])
    p = {"001": paper()}
    folder = tmp_path / "session"
    stage = live.initial(p)
    a = sessions.execute(stage, folder, True)
    assert a["001"]["issue"] == "exit" and len(records) == 1
    assert sessions.project(a)["001"] == {"marks": None, "usage": None, "issue": "exit"}
    assert a == sessions.execute(stage, folder)
    assert a == sessions.execute(stage, folder, True) and len(records) == 1
    (folder / "001" / "events.jsonl").write_bytes(b"x")
    with pytest.raises(ValueError):
        sessions.execute(stage, folder)
