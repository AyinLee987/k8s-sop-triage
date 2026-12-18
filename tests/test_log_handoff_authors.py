"""Replay the machine check on saved public answers, not the authors themselves."""

import json
from hashlib import sha256
from pathlib import Path

from log_handoff_case import handoff, history

from triage import decision_drift, decision_format


def test_public_handoffs_do_not_inherit_the_synthetic_control():
    path = Path(__file__).with_name("fixtures") / "log_handoff_authors.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["sha256"] == sha256(handoff().encode()).hexdigest()
    assert len(data["drafts"]) == 3
    for draft, review in zip(data["drafts"], data["reviews"], strict=True):
        assert review == {"decision": "keep", "changes": []}
        message = {"role": "assistant", "content": json.dumps(draft, ensure_ascii=False)}
        assert decision_format.inspect(message)["final"] == "complete"
        assert [r["object"] for r in draft["root_causes"]] == ["paymentservice"]
        assert {r["object"] for r in draft["not_causes"]} == {"frontend", "checkoutservice"}
        assert len(draft["not_causes"]) == 2
        assert all(len(r["why"]) <= 80 for r in draft["root_causes"] + draft["not_causes"])
        assert any("截断" in text for text in draft["unexplained"])
        step = decision_drift.pending([*history(), message], compacted=False)
        assert step and step["turn"] == 3
        assert "exclusion_log_checks" not in step
