"""The status sidecar counts prepared inputs. It never stores log text or infers cues from it."""

from types import SimpleNamespace

import pytest
from test_log_window_batch import _fixture

from triage import drift_prompt
from triage import log_status_run as status


def archive():
    return {
        "tool_calls": [{"tool_name": "fetch_pod_logs"} for _ in range(2)],
        "num_llm_calls": 2,
        "result": drift_prompt._READER_GUIDE,
    }


def test_one_batch_two_observations_and_fresh_zero():
    entry = SimpleNamespace(write_json_file=lambda path, data: data)
    writer = entry.write_json_file
    data = archive()
    with status.record(entry):
        watch, history, *_ = _fixture(sources=True, streams=(0, 1))
        displayed = watch.input(history, compacted=False)
        size = sum(
            len(a["content"].encode()) - len(b["content"].encode())
            for a, b in zip(displayed[2:], history[2:], strict=True)
        )
        assert watch.input(history, compacted=False) is history
        answer = entry.write_json_file("", data)
        assert status.valid(answer)
        assert answer[status.SUMMARY] == {"turns": 1, "notes": 2, "bytes": size}
    assert entry.write_json_file is writer and data == archive()
    with status.record(entry):
        for options in ({"compacted": True}, {"compacted": False, "max_added_bytes": 1}):
            watch, history, *_ = _fixture(sources=True)
            assert watch.input(history, **options) is history
        answer = entry.write_json_file("", data)
        assert status.valid(answer)
        assert answer[status.SUMMARY] == {"turns": 0, "notes": 0, "bytes": 0}


@pytest.mark.parametrize("field", list(status.FIELDS))
def test_conflict_releases_writer_without_retry(field):
    entry = SimpleNamespace(write_json_file=lambda *_: pytest.fail("conflicting file"))
    writer = entry.write_json_file
    with pytest.raises(ValueError, match="conflicting"), status.record(entry):
        with pytest.raises(ValueError, match="nested"), status.record(entry):
            pytest.fail("unexpected nesting")
        entry.write_json_file("", {field: None})
    assert entry.write_json_file is writer


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"turns": True},
        {"turns": 2},
        {"turns": 0},
        {"notes": 3},
        {"notes": 0},
        {"bytes": 1025},
        {"bytes": -1},
        {"bytes": True},
        {"id": 0},
    ],
)
def test_reject_impossible_counts_and_unexpected_identifiers(bad):
    data = archive()
    sample = {"turns": 1, "notes": 2, "bytes": 1024}
    assert status.valid({**data, status.SUMMARY: sample})
    if bad:
        bad = {**sample, **bad}
    assert not status.valid({**data, status.SUMMARY: bad})
