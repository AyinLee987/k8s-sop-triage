"""R305. Never fill in a sibling diagnosis with information from another decision."""

from scripts import preflight_priority as p


def test_simultaneous_signals_and_prior_turn_filters(monkeypatch):
    first = {"role": "assistant", "tool_calls": [{}]}
    second = {"role": "assistant", "tool_calls": [{}, {}]}
    seen = []

    def pending(history, *, compacted):
        assert not compacted and len(history) in (1, 3)
        seen.append(len(history))
        return {"turn": len(seen)}

    def actions(step):
        if step["turn"] == 1:
            return [{"kind": "metadata_path", "turn": 1, "issued": 1}]
        return [
            {"kind": "literal_log_time", "turn": 1, "issued": 1},
            {"kind": "invalid_column_path", "turn": 2, "issued": 3},
            {"kind": "invalid_field_selector", "turn": 2, "issued": 3},
            {"kind": "invalid_arguments", "turn": 2, "issued": 2},
        ]

    monkeypatch.setattr(p.decision_drift, "pending", pending)
    monkeypatch.setattr(p.decision_drift, "actions", actions)
    assert p.first_explicit([first, {"role": "tool"}, second, first]) == [2, 3]
    assert seen == [1, 3]


def test_older_pilot_positions_have_not_changed():
    saved = p.verified()
    old = p.batch.verified()["cases"]
    assert set(saved["pilot"]) == set(old)
    for case, row in saved["pilot"].items():
        for k in p.batch.STRATEGIES:
            assert row[k] == old[case][k]["ids"]
