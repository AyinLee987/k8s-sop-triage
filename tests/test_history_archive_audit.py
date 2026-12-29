from pathlib import Path

import pytest

from scripts import history_archive_audit as audit

h = audit.h


def save(folder, name, obj):
    h.put(folder / (name + ".json"), obj)


def fake(folder: Path, *, status=0, model=h.EDITOR):
    task = audit.first
    save(folder, "input", {"prompt": "same", "model": model, "effort": "high"})
    save(folder, "schema", task.SHAPE)
    save(
        folder,
        "exit",
        {
            "elapsed": 2,
            "status": status,
            "args": h.digest(h.arguments(folder, h.EDITOR, False)),
        },
    )
    payload = {
        "alerts": [
            {
                "section": "body",
                "index": 0,
                "quote": "次因是目录切换引发错误",
                "phenomenon": "切换",
                "why": "早于采样",
            }
        ]
    }
    events = [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": h.encode(payload)},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 16, "output_tokens": 8, "cached_input_tokens": 7},
        },
    ]
    (folder / "events.jsonl").write_text(
        "\n".join(map(h.encode, events)), encoding="utf-8"
    )


def forbid_launch(*args, **kwargs):
    pytest.fail("an audit must not start any sessions")


def read(folder):
    return audit.recover(
        folder, audit.first, {"body": "次因是目录切换引发错误。"}, "body", "same"
    )


def test_readback_of_coordinates_cannot_trust_labels(tmp_path, monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "run", forbid_launch)
    fake(tmp_path)
    receipt = read(tmp_path)
    assert receipt["marks"] == [["body", 0, [0, 11]]]
    record = {
        "issue": "",
        "usage": [16, 8, 7],
        "alerts": [["body", 0, [0, 11], "other"]],
    }
    audit.verify_record(receipt, record)
    record["alerts"][0][3] = "catalog_error"
    audit.verify_record(receipt, record)
    record["alerts"][0][2][0] = 1
    with pytest.raises(ValueError):
        audit.verify_record(receipt, record)


def test_different_model_rejected(tmp_path):
    fake(tmp_path, model=h.EXECUTOR)
    with pytest.raises(ValueError):
        read(tmp_path)


def test_timeout_never_turns_into_a_clean_negative_read(tmp_path):
    fake(tmp_path, status="timeout")
    receipt = read(tmp_path)
    audit.verify_record(receipt, {"issue": "exit", "usage": None, "alerts": []})
    with pytest.raises(ValueError):
        audit.verify_record(receipt, {"issue": "", "usage": None, "alerts": []})
