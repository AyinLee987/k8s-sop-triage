"""Protected layout, provider boundaries and redacted output using only synthetic logs."""

import json

import pytest
from test_log_table import sample
from test_trajectory_cost import SECRET, fixture, result

from scripts import cache_sensitivity as cost
from triage import log_table


def _data():
    data = fixture([result(sample()), result(sample(), partial=True)], [result("not found", status="no_data")])
    return dict(data, prompt_version="v4", result=SECRET)


def _counter(text):
    # The layout shortens one history message by 8 reference tokens.
    return 12 if log_table.INTRO in text else 20


@pytest.fixture
def files(tmp_path, monkeypatch):
    names = ("FL02-r1.json", "FL02-r2.json")
    monkeypatch.setattr(cost.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(cost.trajectory_cost, "FILES", names)
    for name in names:
        (tmp_path / name).write_text(json.dumps(_data()), encoding="utf8")
    return tmp_path


def test_count_raw_and_compacted_messages_from_the_same_read(files, monkeypatch):
    read = cost.holmes_io.read_response
    reads = []

    def once(path):
        assert path not in reads
        reads.append(path)
        return read(path)

    monkeypatch.setattr(cost.holmes_io, "read_response", once)
    report = cost.collect(_counter, cached_bp=1000, loss_points=[0, 100])
    assert len(reads) == 2
    assert report["counts"] == {
        "cached_input": 156,
        "uncached_input": 44,
        "log_calls": 6,
        "messages_changed": 2,
        "messages_restored": 2,
        "carried_reference_tokens": 200,
        "removed_reference_tokens": 32,
    }
    assert report["removed_hits_min"] == 0 and report["removed_hits_max"] == 32
    assert report["scenarios"][0]["saved_max"] == 32
    assert report["scenarios"][0]["saved_min"] == 3.2
    assert SECRET not in json.dumps(report)


def test_last_call_assumption_only_changes_feasible_splits(files):
    primary, split = [
        cost.collect(_counter, cached_bp=1000, loss_points=[0], split_last=v) for v in (False, True)
    ]
    assert primary["counts"] == split["counts"]
    assert primary["segments"] == "per_investigation"
    assert split["segments"] == "assume_final_usage_separate"
    # One copy enters the final call with only 5 misses, hence at least 3 deleted hits per run.
    assert split["removed_hits_min"] == 6
    assert split["scenarios"][0]["saved_max"] == 26.6
    assert split["baseline_input_cost"] == primary["baseline_input_cost"] == 59.6


def test_no_conversion_leaves_even_full_loss_and_large_overhead_uncharged(files):
    out = cost.collect(lambda _: 42, cached_bp=0, loss_points=[10000], extra_per_run=400)
    assert out["changed_runs"] == out["removed"] == 0
    assert out["scenarios"][0]["saved_min"] == out["scenarios"][0]["saved_max"] == 0


def test_reference_delta_cannot_exceed_the_input_capacity_of_its_segment(files):
    def expensive(text):
        return 1 if log_table.INTRO in text else 45

    assert cost.collect(expensive, cached_bp=1000, loss_points=[0])["removed"] == 176
    with pytest.raises(ValueError):
        cost.collect(expensive, cached_bp=1000, loss_points=[0], split_last=True)


def test_cli_handles_multiple_losses_and_refuses_overwrite_without_echoing_identifiers(
    files, monkeypatch, capsys
):
    monkeypatch.setattr(cost.log_table_eval, "local_tokenizer", lambda path: _counter)
    out = files / "aggregate.json"
    args = [
        "--tokenizer",
        SECRET,
        "--out",
        str(out),
        "--cached-bp",
        "1000",
        "--extra-per-run",
        "2",
        "--loss-bp",
        "10000",
        "--loss-bp",
        "0",
        "--loss-bp",
        "10000",
    ]
    cost.main(args)
    text = out.read_text(encoding="utf8")
    report = json.loads(text)
    assert [r["loss_bp"] for r in report["scenarios"]] == [0, 10000]
    assert report["scenarios"][0]["saved_min"] == -0.8
    with pytest.raises(SystemExit):
        cost.main(args)
    captured = capsys.readouterr()
    for word in (SECRET, "FL02", "tool_call_id", str(files)):
        assert word not in text + captured.out + captured.err
    assert out.read_text(encoding="utf8") == text


@pytest.mark.parametrize(
    "change",
    [
        {"cached_tokens": 101},
        {"num_compactions": 1},
        {"usage_incomplete": 1},
        {"usage_incomplete": True},
        {"prompt_version": "v3"},
        {"coach_feedback_mode": "tool-errors-v2"},
        {"result": "mismatch"},
        {"record_only": True},
        None,
    ],
)
def test_bad_last_record_cannot_publish_a_partial_aggregate(files, monkeypatch, capsys, change):
    path = files / "FL02-r2.json"
    if change is None:
        path.unlink()
    else:
        path.write_text(json.dumps(_data() | change), encoding="utf8")
    monkeypatch.setattr(cost.log_table_eval, "local_tokenizer", lambda path: _counter)
    out = files / "result.json"
    with pytest.raises(SystemExit) as error:
        cost.main(["--tokenizer", SECRET, "--out", str(out), "--cached-bp", "1000"])
    streams = capsys.readouterr()
    assert error.value.code == 2 and not out.exists()
    assert not streams.out and SECRET not in streams.err
