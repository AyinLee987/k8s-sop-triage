"""Same visible retries need not imply equal coverage of the previous instance."""

import json
from types import SimpleNamespace

import pytest

from scripts import log_source_handoffs as audit


@pytest.mark.parametrize("distinct,unique", [(False, 1), (True, 2)])
def test_same_number_of_lines_and_retry_events_different_unique_attempts(distinct, unique):
    sample = audit.current(distinct)
    events = [json.loads(text) for _, text in sample.rows]
    assert len(events) == 3 and all(500 <= ms <= 830 for ms, _ in sample.rows)
    ids = [e["attempt_id"] for e in events if e["event"] == "retry"]
    assert len(ids) == 2 and len(set(ids)) == unique
    assert all(e["request"] == audit._ORDER for e in events)
    assert "n73" not in audit._wire(sample) and "n73" in audit._prior(sample)


def test_collision_counts_every_row_even_when_label_is_repeated():
    def make(first, second, exact):
        return SimpleNamespace(inputs=[first, second], lower=("t54",), exact=exact)

    full = make("failed", "reply", True)
    same = make("failed", "reply", False)
    assert audit._collisions([full, same, full]) == 3
    assert audit._collisions([full, make("failed", "other", False), make("different", "reply", False)]) == 0
    assert audit._collisions([same, same]) == 0
