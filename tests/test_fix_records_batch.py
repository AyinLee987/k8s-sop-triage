"""CLI preflight and the OS lock run entirely against synthetic inputs."""

import sys
from unittest.mock import Mock

import pytest

from scripts import fix_records as fr
from triage.batch_journal import lock


@pytest.fixture
def batch(monkeypatch, tmp_path):
    good = {"id": "one", "app": "boutique", "pool": "learn"}
    scenarios = [good, {**good, "id": "two"}, {**good, "id": "wrong", "app": "other"},
                 {**good, "id": "held", "split": "holdout"}, {**good, "id": "outside", "pool": "test"}]
    monkeypatch.setattr(fr, "REPO", tmp_path)
    monkeypatch.setattr(fr, "load_scenarios", lambda **kw: scenarios)
    monkeypatch.setattr(fr, "load_dotenv", Mock())
    monkeypatch.setattr(fr, "_run", Mock(return_value=0))
    monkeypatch.setattr(fr, "KubectlRunner", lambda **kw: pytest.fail("unexpected cluster access"))

    def invoke(*ids, tag="offline"):
        monkeypatch.setattr(sys, "argv", ["fix_records.py", *ids, "--tag", tag])
        return fr.main()

    return invoke, tmp_path / "results" / "fix_records" / "offline", scenarios


@pytest.mark.parametrize("tail", ["unknown", "one", "two,one", "two,", "wrong", "held", "outside", "../one"])
def test_invalid_later_input_prevents_even_first_attempt(batch, tail):
    invoke, folder, _ = batch
    with pytest.raises(SystemExit):
        invoke("one", tail)
    fr._run.assert_not_called()
    assert not folder.exists()


@pytest.mark.parametrize("tag", ["", ".", "..", "../x", r"x\y", "x/y", "a:b", "a."])
def test_invalid_tag_rejected_before_execution(batch, tag):
    invoke, folder, _ = batch
    with pytest.raises(SystemExit):
        invoke("one", tag=tag)
    fr._run.assert_not_called()
    assert not folder.parent.exists()


def test_ambiguous_catalog_entry_does_not_shadow_prior_check(batch):
    invoke, _, scenarios = batch
    scenarios.append(dict(scenarios[1]))
    with pytest.raises(SystemExit):
        invoke("one,two")
    fr._run.assert_not_called()


def test_tag_is_exclusive_for_batch_and_direct_calls_then_released(batch):
    invoke, folder, scenarios = batch
    with lock(folder, "fix"):
        with pytest.raises(SystemExit, match="already running"):
            invoke("one,two")
        with pytest.raises(SystemExit, match="already running"):
            fr.run(scenarios[0], "offline")
    fr._run.assert_not_called()

    def checked(sc, directory):
        assert directory == folder
        with pytest.raises(SystemExit, match="already running"), lock(folder, "fix"):
            pytest.fail("not locked")
        return 0

    fr._run.side_effect = checked
    assert invoke("two,one") == 0
    assert [call.args[0]["id"] for call in fr._run.call_args_list] == ["two", "one"]
    with lock(folder, "fix"):
        pass


def test_dirty_namespace_stops_batch(batch):
    invoke, _, _ = batch
    fr._run.return_value = 2
    assert invoke("one,two") == 2
    fr._run.assert_called_once()


def test_output_failure_stops_batch_and_releases_lock(batch):
    invoke, folder, _ = batch
    fr._run.side_effect = OSError("disk full")
    with pytest.raises(OSError, match="disk full"):
        invoke("one,two")
    fr._run.assert_called_once()
    with lock(folder, "fix"):
        pass


def test_unexpected_existing_directory_is_never_renamed(batch):
    _, folder, _ = batch
    target = folder / "one.json"
    target.mkdir(parents=True)
    with pytest.raises(SystemExit):
        fr._archive_previous(target)
    assert target.is_dir() and not list(folder.glob("previous-*"))
