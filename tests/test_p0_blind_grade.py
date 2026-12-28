"""Use synthetic references, answers and CLI events. No model or archive."""

import json

import pytest

from scripts import harness_session as session
from scripts import p0_blind_grade as grader


def _truth(name="api", decidable=True):
    return {"object": {"name": name}, "mechanism": "cpu", "decidable": decidable}


def _cause(name="api", item=1, position="对", mechanism="对"):
    return {
        "target": name,
        "position": position,
        "mechanism": mechanism,
        "item": item,
        "quote": name if item else "未提及",
        "why": "依据合成材料",
    }


def _extra(item):
    return {
        "target": "api",
        "kind": "其他",
        "item": item,
        "quote": "旁支",
        "why": "独立多报",
    }


def _review(roots):
    present = bool(roots and roots[0]["desc"] == "主因")
    return {
        "causes": [_cause() if present else _cause("api", 0, "错", "-")],
        "extras": [
            _extra(i) for i, root in enumerate(roots, 1) if "旁支" in root["desc"]
        ],
        "note": "",
    }


def _roots():
    return [{"object": "api", "desc": "主因"}, {"object": "api", "desc": "旁支"}]


@pytest.mark.parametrize(
    "decidable,mechanism,ok,strict",
    [
        (False, "如实未定", True, False),
        (True, "如实未定", False, False),
        (False, "没定", False, False),
        (False, "对", True, True),
        (True, "错", False, False),
    ],
)
def test_score_is_derived_from_reference(decidable, mechanism, ok, strict):
    roots = _roots()[:1]
    review = _review(roots)
    review["causes"][0]["mechanism"] = mechanism
    result = grader._evaluate(review, [_truth(decidable=decidable)], roots)
    assert result["success"] is ok and result["strict"] is strict
    assert result["causes"][0]["expected"] == "cpu"
    assert result["causes"][0]["decidable"] is decidable


def test_every_truth_required_and_distinct_extras_survive():
    roots = _roots() + [{"object": "api", "desc": "第三项旁支"}]
    report = _review(roots)
    targets = grader._targets({**_truth(), "also": [_truth("db")]})
    with pytest.raises(ValueError, match="count"):
        grader._evaluate(report, targets, roots)
    report["causes"].append(_cause("db", 0, "错", "-"))
    result = grader._evaluate(report, targets, roots)
    assert not result["success"] and len(result["extras"]) == 2
    assert result["causes"][0]["ok"] and not result["causes"][1]["ok"]
    report["causes"].reverse()
    with pytest.raises(ValueError, match="order"):
        grader._evaluate(report, targets, roots)


@pytest.mark.parametrize(
    "bad",
    [
        {"target": "wrong"},
        {"position": "错"},
        {"mechanism": "-"},
        {"decidable": False},
        {"quote": "旁支"},
        {"item": True},
        {"item": 0},
        {"item": 3},
        {"why": ""},
    ],
)
def test_reject_invalid_model_evidence_or_truth_overrides(bad):
    roots = _roots()
    report = _review(roots)
    report["causes"][0].update(bad)
    with pytest.raises(ValueError):
        grader._evaluate(report, [_truth()], roots)


def test_unscored_roots_and_missing_decidability_are_not_accepted():
    with pytest.raises(ValueError, match="unaccounted"):
        grader._evaluate(_review(_roots()[:1]), [_truth()], _roots())
    with pytest.raises(ValueError, match="decidability"):
        grader._targets(_truth(decidable=None))
    result = grader._evaluate(_review([]), [_truth()], [])
    assert not result["success"]


@pytest.fixture
def trial(monkeypatch, tmp_path):
    bank = {key: _truth() for key in ("FL04", "FL09", "FL10")}
    monkeypatch.setattr(grader, "_references", lambda: (bank, {"how": "synthetic"}))
    packets = {}

    def fake(folder, prompt, shape):
        assert prompt.startswith(grader.TASK)
        packet = json.loads(prompt[len(grader.TASK) :])
        assert not any(case in prompt for case in grader.CASES)
        assert "SECRET" not in prompt
        assert set(packet) == {"rules", "truth", "targets", "answers"}
        assert list(packet["answers"]) == shape["required"]
        assert all(set(v) == {"root_causes"} for v in packet["answers"].values())
        packets[folder] = packet
        result = {}
        for tag, version in packet["answers"].items():
            roots = version["root_causes"]
            answer = _review(roots)
            if folder.name == "j2" and len(roots) == 1:
                answer["causes"][0]["mechanism"] = "错"
            result[tag] = answer
        folder.mkdir(parents=True)
        ident = session.digest([session.EDITOR, prompt, shape, None])
        args = {"prompt": prompt, "model": session.EDITOR, "input_hash": ident}
        session.put(folder / "input.json", args)
        session.put(folder / "schema.json", shape)
        usage = {"input_tokens": 2, "output_tokens": 1}
        raw = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": session.encode(result)},
            },
            {"type": "turn.completed", "usage": usage},
        ]
        (folder / "events.jsonl").write_text(
            "\n".join(map(session.encode, raw)), encoding="utf-8"
        )
        session.put(
            folder / "session.json",
            {
                "model": session.EDITOR,
                "effort": "high",
                "input_hash": ident,
                "result": result,
                "reads": [],
                "usage": usage,
                "seconds": 1.1,
            },
        )

    monkeypatch.setattr(session, "call", fake)
    cases = {c: {"root_causes": _roots(), "body": "SECRET"} for c in grader.CASES}
    moves = {c: [2, 0, 2] for c in grader.CASES}
    return tmp_path / "private", cases, moves, packets


def test_two_independent_sessions_per_case_and_read_only_replay(trial, monkeypatch):
    root, cases, moves, packets = trial
    results = grader.grade(root, cases, moves)
    assert len(packets) == 8
    for case in grader.CASES:
        assert len(cases[case]["root_causes"]) == 2
        assert set(results[case]) == {"0", "2"}
        assert results[case]["0"]["votes"] == [False, False]
        assert not results[case]["0"]["detail_disagree"]
        assert results[case]["2"]["votes"] == [True, False]
        assert results[case]["2"]["disagree"] and results[case]["2"]["detail_disagree"]
    monkeypatch.setattr(
        session, "call", lambda *args: pytest.fail("cannot run in audit")
    )
    assert grader.grade(root, cases, moves, audit=True) == results
    folder = next(iter(packets))
    (folder / "events.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="incomplete"):
        grader.grade(root, cases, moves, audit=True)


def test_no_relabelling_and_no_model_in_audit(trial):
    root, cases, moves, packets = trial
    with pytest.raises(FileNotFoundError):
        grader.grade(root, cases, moves, audit=True)
    assert not root.exists() and not packets
    grader.grade(root, cases, moves)
    cases["FL04-r2"]["root_causes"][0]["object"] = "changed"
    with pytest.raises(ValueError, match="changed grade inputs"):
        grader.grade(root, cases, moves)
    assert len(packets) == 8


def test_invalid_vote_does_not_invalidate_other_versions(trial):
    root, cases, moves, _ = trial
    moves["FL10-r1"].append(1)
    # The synthetic second reader gives a mechanism despite position being wrong.
    result = grader.grade(root, cases, moves)["FL10-r1"]
    assert result["1"]["votes"] == [False, None]
    assert result["1"]["missing"] == 1 and not result["1"]["disagree"]
    assert result["2"]["votes"] == [True, False]


@pytest.mark.parametrize("selected", [[1], [True, 0], [0, -1], [0, 3]])
def test_bad_moves_never_reach_session(trial, selected):
    root, cases, moves, packets = trial
    moves["FL09-r2"] = selected
    with pytest.raises(ValueError):
        grader.grade(root, cases, moves)
    assert not packets and not root.exists()
