"""Synthetic clocks, sealed text, input checks and local command contract."""

import json
import sys

import pytest

from scripts import incident_run as study


def sample():
    return {
        "namespace": "shop",
        "resources": {k: [] for k in study.reader.view._KINDS},
        "logs": {},
        "ticket": "ticket",
        "start": "2026-01-01T00:00:01Z",
        "cut": "2026-01-01T00:07:00Z",
    }


def test_identifier_join():
    raw = sample()
    a, b = (
        "11111111-abcd-abcd-1234-333333333333",
        "22222222-abcd-abcd-1234-222222222222",
    )
    raw["resources"]["pods"] = [{"uid": a, "children": [{"uid": b}, {"uid": a}]}]
    item = study.alias_objects(raw)["resources"]["pods"][0]
    assert item["uid"] == item["children"][1]["uid"] != item["children"][0]["uid"]
    assert a not in str(item) and b not in str(item)
    assert raw["resources"]["pods"][0]["uid"] == a
    with pytest.raises(ValueError):
        study.alias_objects({"resources": {"uid": ""}})


@pytest.mark.parametrize(
    "text",
    [
        "FL05",
        "FT09",
        "FV01",
        "a@example.test",
        "credit_card_number",
        "PaymentService#Charge invoked X",
        "Transaction processed: 00",
    ],
)
def test_input_boundaries(text):
    raw = sample()
    study.validate(raw)
    with pytest.raises(ValueError):
        study.validate({**raw, "ticket": text})


def test_no_review_prompt_or_unrelated_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(study.h.shutil, "which", lambda name: "codex")
    cmd = study.cli(tmp_path)
    assert "--output-schema" not in cmd
    assert "gpt-6.2-sol" in cmd and 'model_reasoning_effort="high"' in cmd
    assert study.reader.CHECK not in study.PROMPT
    assert "复核" not in study.PROMPT
    assert "inspect" in study.PROMPT and "handoff" in study.PROMPT


def test_timed_handoffs(monkeypatch):
    monkeypatch.setattr(study.events, "verify", lambda e, r: [])
    first = {
        "tool": "handoff",
        "ok": True,
        "arguments": {"stage": "findings"},
        "issued": 1,
        "ms": 86000,
    }
    report = {**first, "issued": 2, "ms": 219000, "arguments": {"stage": "report"}}
    public = {"issues": [], "usage": {"input_tokens": 1}, "final": "ok"}
    rows = [first, report]
    assert study.deadlines(rows[:1]) == 720000
    assert study.deadlines(rows) == 399000
    assert study.assessment(rows, public, 399000, 0)["issues"] == []
    assert study.assessment(rows, public, 399001, 0)["issues"] == ["timeout"]
    assert "unfinished" in study.assessment(rows, public, 300000, 1)["issues"]
    assert "missing_handoff" in study.assessment([first], public, 380000, 0)["issues"]
    assert (
        "handoff_boundary"
        in study.assessment(
            rows + [{"tool": "inspect", "ok": False}], public, 380000, 0
        )["issues"]
    )


def test_no_model_smoke(tmp_path, monkeypatch):
    # Fake subprocess emits one final and no tools. Keep as an incomplete session.
    monkeypatch.setattr(
        study,
        "cli",
        lambda folder: [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import sys;sys.stdin.buffer.read();print("
            + repr(
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {
                            "type": "agent_message",
                            "phase": "final_answer",
                            "text": "sealed",
                        },
                    }
                )
            )
            + ");print("
            + repr(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1}}))
            + ")",
        ],
    )
    root = tmp_path / "round"
    study.start(sample(), root)
    for n in range(1, 5):
        p = root / f"{n:02}"
        data = study.h.get(p / "public.json")
        assert data["assessment"]["issues"] == ["missing_handoff"]
        assert "sealed" not in json.dumps(data)
        assert study.h.get(p / "retrospective.json") == {"answer": "sealed"}
    with pytest.raises(FileExistsError):
        study.start(sample(), root)
