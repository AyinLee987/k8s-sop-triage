"""Synthetic stand-ins for a single FL learning run and the complete cohort."""

import json
from copy import deepcopy

import pytest
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import dispatch_review as cli


@pytest.fixture
def bank(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(cli.trajectory_cost, "FILES", ("FL04-r3.json", "FL05-r1.json"))
    for name, item in zip(
        cli.trajectory_cost.FILES,
        (_raw([_service()], [_reduced()]), _raw([result(params=CONFLICT)])),
        strict=True,
    ):
        (tmp_path / name).write_text(json.dumps(item), encoding="utf8")
    (tmp_path / "unrelated.json").write_text("never read", encoding="utf8")
    return tmp_path


def _data(capsys, *args):
    assert cli.main([*args, "--json"]) == 0
    actual = capsys.readouterr()
    assert not actual.err
    return json.loads(actual.out)


def _error(capsys, *args):
    with pytest.raises(SystemExit) as exc:
        cli.main(list(args))
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out and output.err == "Cannot verify the selected messages or turn.\n"


def test_exact_label_and_complete_bank_are_two_views_of_the_same_prefixes(bank, capsys):
    all_runs = _data(capsys, "--learn")
    assert all_runs["counts"] == {
        "runs": 2,
        "with_notices": 2,
        "decisions": 5,
        "batches": 3,
        "requests": 3,
        "notices": 2,
        "previews": 1,
    }
    assert all_runs["categories"] == {"table_columns": 1, "log_filter": 1}
    assert [r["run"] for r in all_runs["reviews"]] == ["FL04-r3", "FL05-r1"]
    for r in all_runs["reviews"]:
        args = ["--run", r["run"]]
        assert _data(capsys, *args)["reviews"] == [r]
        assert _data(capsys, *args, "--turn", str(r["turn"]))["reviews"] == [r]
    (empty,) = _data(capsys, "--run", "FL04-r3", "--turn", "3")["reviews"]
    assert empty == {"run": "FL04-r3", "state": "empty", "items": [], "turn": 3, "batch_size": 0}
    assert cli.main(["--run", "FL04-r3", "--turn", "1"]) == 0
    assert "本批未触发" in capsys.readouterr().out


def test_neither_the_recorded_answer_nor_the_archive_affect_the_drafts(bank, capsys):
    args = ["--run", "FL04-r3", "--turn", "2"]
    baseline = _data(capsys, *args)
    source = bank / "FL04-r3.json"
    raw = json.loads(source.read_bytes())
    raw.update(result="private-future-answer", tool_calls=[None], grade="private-future-grade")
    raw["messages"][-2:] = [{"role": "broken"}]
    source.write_text(json.dumps(raw), encoding="utf8")
    assert _data(capsys, *args) == baseline
    _error(capsys, "--run", "FL04-r3")


@pytest.mark.parametrize(
    "args",
    [
        ["--learn", "--turn", "1"],
        ["--run", "../FL04-r3"],
        ["--run", "FL04-r3.json"],
        ["--run", "unrelated"],
        ["--run", "FL04-r3", "--turn", "0"],
        ["--run", "FL04-r3", "--turn", "4"],
    ],
)
def test_unknown_names_and_invalid_coordinates(bank, capsys, args):
    _error(capsys, *args)


@pytest.mark.parametrize(
    "issue", ["absent", "linked", "duplicate", "conflict", "compacted", "boolean", "mode", "prefix"]
)
def test_a_failed_second_record_never_publishes_the_first(bank, capsys, issue, monkeypatch):
    path = bank / "FL05-r1.json"
    raw = json.loads(path.read_bytes())
    if issue in ("absent", "linked"):
        path.unlink()
        if issue == "linked":
            try:
                path.symlink_to(bank / "FL04-r3.json")
            except OSError:
                # Windows accounts may lack symlink rights. Keep a valid file so the link guard is decisive.
                path.write_text(json.dumps(raw), encoding="utf8")
                actual = cli.Path.is_symlink
                monkeypatch.setattr(cli.Path, "is_symlink", lambda self: self == path or actual(self))
    elif issue == "duplicate":
        path.write_text('{"messages":[],"messages":[]}', encoding="utf8")
    else:
        if issue == "conflict":
            raw["conversation_history"] = deepcopy(raw["messages"])
            raw["conversation_history"][0]["content"] = "private-conflict"
        elif issue == "mode":
            raw["coach_feedback_mode"] = "private-mode"
        elif issue == "prefix":
            raw["messages"] = [{"role": "assistant", "tool_calls": [None]}]
        else:
            raw["num_compactions"] = 1 if issue == "compacted" else False
        path.write_text(json.dumps(raw), encoding="utf8")
    _error(capsys, "--learn")
    assert _data(capsys, "--run", "FL04-r3")["counts"]["notices"] == 1
