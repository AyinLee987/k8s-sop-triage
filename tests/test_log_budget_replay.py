"""Visible levels and simulated hidden levels are separate inputs with a common target."""

import json

import pytest
from test_log_reduced import LOW, WARN, done, fixture

from experiments.log_sample import reduced as r
from scripts import log_budget_replay as cli


def test_auxiliary_method_consults_tail_only_and_does_not_change_fixed_trial():
    cases = [
        fixture(LOW, LOW, done(), tail=[WARN]),
        fixture(LOW, WARN),
    ]
    old = r.evaluate(cases)
    new = r.evaluate(cases, compare_visible=True)
    assert new["visible"] == {"hit": "1", "requests": "1", "lines": "3", "choices": 1}
    assert new["severity"]["hit"] == "0" and new["size"]["hit"] == "1"
    assert new["random"]["requests"] == "1/2"
    new.pop("visible")
    for method in ("random", "size", "severity"):
        new[method].pop("requests")
    assert new == old
    with pytest.raises(ValueError):
        r.summarize([{**old, "skipped": 0}, {**r.evaluate(cases, compare_visible=True), "skipped": 0}])


def test_moving_the_cut_changes_both_eligibility_and_prior_visibility():
    cases = [r._Page("frontend-private", 1, (done(), WARN, LOW))]
    a, b, c = [r.evaluate(cases, tail=n, compare_visible=True) for n in (1, 2, 3)]
    assert (a["alert"], b["alert"], c["alert"]) == (1, 0, 0)
    assert [x["visible"]["lines"] for x in (a, b, c)] == ["2", "1", "0"]
    assert a["new_5xx"] == b["new_5xx"] == c["seen_5xx"] == 1
    assert c["new_5xx"] == c["oracle"] == c["candidates"] == 0
    for value in (0, True, False, -1, "5", 10.0):
        with pytest.raises(ValueError):
            r.evaluate(cases, tail=value)


def test_same_visible_signal_after_hidden_label_swap(monkeypatch):
    calls = []
    original = r.rank

    def spy(sizes, hints):
        calls.append((sizes, hints))
        return original(sizes, hints)

    monkeypatch.setattr(r, "rank", spy)
    first = r.evaluate([fixture(done(level="warn"), tail=[WARN]), fixture(LOW)], compare_visible=True)
    second = r.evaluate([fixture(WARN, tail=[WARN]), fixture(done())], compare_visible=True)
    assert calls[0] == calls[2] and calls[1] == calls[3] and len(calls) == 4
    assert first["visible"]["hit"] == "1" and second["visible"]["hit"] == "0"


def test_all_caps_one_input_read_and_private_data_stays_local(monkeypatch, capsys):
    cohort = []

    def read(path):
        cohort.append(path)
        return [fixture(done(), done("private-second"), tail=[WARN]), fixture(LOW)]

    monkeypatch.setattr(cli.trajectory_cost, "sources", lambda _: ["private-file", "second"])
    monkeypatch.setattr(cli, "read_response", read)
    monkeypatch.setattr(r, "_pages", lambda raw: (raw, 0))
    results = cli.collect()
    assert cohort == ["private-file", "second"]
    assert tuple(map(int, results)) == cli.CAPS
    assert results["160"]["empty"] == 2
    assert results["10"]["visible"]["requests"] == "4" and results["10"]["oracle"] == 2
    monkeypatch.setattr(cli, "collect", lambda: results)
    cli.main(["--json"])
    data = capsys.readouterr().out
    assert "private" not in data and json.loads(data) == results
    cli.main([])
    text = capsys.readouterr().out
    assert "private" not in text and "预计额外展开行数" in text and "2 份学习调查" in text


def test_failure_never_prints_payload(monkeypatch, capsys):
    def fail():
        raise ValueError("private")

    monkeypatch.setattr(cli, "collect", fail)
    with pytest.raises(SystemExit):
        cli.main([])
    captured = capsys.readouterr()
    assert not captured.out and "private" not in captured.err
