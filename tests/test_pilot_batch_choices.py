"""R304 counts both positions and the otherwise unblocked siblings in each batch."""

import pytest

from scripts import pilot_batch_choices as b


def _call(text, name="fetch_pod_logs"):
    return {"function": {"name": name, "arguments": text}}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"start_time":"null"}', True),
        ('{"end_time":"null"}', True),
        ('{"start_time":null}', False),
        ('{"filter":"null"}', False),
        ('{"filter":{"start_time":"null"}}', False),
        ('{"start_time":"null","start_time":null}', False),
        ('{"start_time":}', True),
        ("[]", False),
    ],
)
def test_local_has_no_provider_or_history_dependency(text, expected):
    assert b.local(_call(text)) is expected
    assert not b.local(_call(text, "other"))


def test_positions_preserve_siblings_and_multiple_batches(monkeypatch):
    seen = []

    def flags(prefix):
        seen.append(len(prefix))
        return {2, 3} if len(prefix) == 1 else {4}

    monkeypatch.setattr(b, "candidates", flags)
    bad = _call('{"end_time":"null"}')
    history = [
        {"role": "assistant", "tool_calls": [_call("{}", "other"), bad, bad]},
        {"role": "tool"},
        {"role": "assistant", "tool_calls": [bad]},
        {"role": "assistant"},
    ]
    assert b.choices(history, {"state": "first", "phase": "reply"}) == {
        "original": [],
        "log_once": [2, 3],
        "log_all": [2, 3, 4],
        "local_all": [2, 3, 4],
    }
    assert seen == [1, 3]


def test_a_mixed_batch_never_counts_as_fully_blockable():
    rows = [
        {"turn": turn, "issued": n, "outcome": r}
        for n, (turn, r) in enumerate(
            [
                (1, "bad_time"),
                (1, "no_data"),
                (1, "returned"),
                (1, "jq_runtime"),
                (2, "bad_time"),
                (2, "missing_parameter"),
                (3, "permission"),
                (3, "bad_time"),
            ],
            1,
        )
    ]
    summary = b.assess(rows, [1, 5, 6, 8])
    assert summary["first"] == "partial"
    assert summary["first_calls"] == 1
    assert summary["fully_covered"] == [2] and summary["other_calls_in_batch"] == [1, 3]
    assert summary["tally"] == {
        "batches": 3,
        "caught": 4,
        "not_rejected": 0,
        "ordinary": 1,
        "empty": 1,
        "other_rejection": 1,
        "other_failure": 1,
    }
    assert not b.assess(rows, [1, 2, 3, 4])["fully_covered"]
    assert b.assess(rows, [1, 2, 3, 4])["tally"]["not_rejected"] == 2


@pytest.mark.parametrize("ids", [[1, 1], [2]])
def test_no_multiple_counting_or_missing_positions(ids):
    with pytest.raises(ValueError):
        b.assess([{"turn": 1, "issued": 1, "outcome": "bad_time"}], ids)


def test_checked_summary_can_be_rebuilt_from_export():
    saved = b.verified()
    assert saved["totals"] == {k: b.summarize(saved["cases"], k) for k in b.STRATEGIES}
    assert all(t["local_all"] == t["log_all"] for t in saved["cases"].values())
    assert saved["batches"] == {"all": 7, "mixed": 20, "none": 306}
    assert saved["totals"]["log_once"]["first"]["exact"] == 12
    assert saved["totals"]["original"]["first"]["exact"] == 6
