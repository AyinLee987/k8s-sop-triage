import json

import pytest

from experiments.log_sample import report_cases
from experiments.log_sample import report_conflict as experiment


@pytest.fixture(scope="module")
def audit():
    return experiment.audit()


def test_no_invented_status_clash_from_other_kinds_of_id_reuse(audit):
    for stats in audit["pressure"]["other"].values():
        assert stats["pairs"] == 160 and not stats["changed"] and not stats["exposed"]


def test_each_trade_costs_an_otherwise_visible_completion(audit):
    same = audit["pressure"]["same"]
    for mode, exposed, losses, cost in (
        ("fixed", 0, 0, 0),
        ("trade", 8, 8, 0),
        ("preserve", 0, 0, 0),
        ("room", 40, 0, 8620),
    ):
        stats = same[mode]
        assert stats["exposed"] == stats["changed"] == stats["distinct"] == exposed
        assert stats["pairs"] == stats["controls_revised"] == 40
        assert stats["visible_false_edits"] == 40 - exposed
        assert stats["lost_completed"] == losses and stats["byte_delta"] == cost
        assert stats["line_delta"] == (40 if mode == "room" else 0)
        for kind in ("slow", "slow_checkout", "paired", "failed"):
            assert not stats["lost_" + kind]


def test_separate_probes_and_unchanged_hundred_cases(audit):
    for mode, stats in audit["reports"].items():
        assert stats["cases"] == 100 and stats["revised"] == 34
        assert not (
            stats["changed"] or stats["false_edits"] or stats["wrong_citation"] or stats["unsupported_edits"]
        )
        probe = audit["probes"][mode]
        assert probe["cases"] == 6 and probe["revised"] == 3
        assert probe["false_edits"] == (3 if mode in ("fixed", "preserve") else 0)
        assert probe["lost_completed"] == (3 if mode == "trade" else 0)


@pytest.mark.parametrize("line", [4, 9, 10, 27])
@pytest.mark.parametrize("reverse", [False, True])
def test_preserve_can_trade_a_redundant_on_screen_copy(line, reverse):
    err, done = report_cases._pair("qA000")
    hidden = {**done, "http.resp.status": 200}
    ordinary = {**hidden, "http.req.id": "qD000"}
    not_found = {**ordinary, "http.req.id": "qY000", "http.resp.status": 404, "http.resp.took_ms": 96}
    raw = report_cases._record(
        {36: err, 37: done},
        {2: ordinary, 3: not_found, line: hidden, 30: ordinary},
        "日志无错误",
        specific=False,
        reverse=reverse,
    )
    screens, requests = experiment.select(raw)
    old = screens["fixed"]
    revised = screens["preserve"]
    assert old.view.extra == {(1, 1), (1, 2), (1, 29)}
    assert revised.view.size <= old.view.size
    assert (1, line - 1) in revised.view.extra and (1, 2) in revised.view.extra
    assert (1, 1) in revised.view.extra or (1, 29) in revised.view.extra
    assert experiment.visibility._visible(old) is not None
    assert experiment.visibility._visible(revised) is None

    def read(screen):
        return experiment.witnesses(requests, screen.view.first | screen.view.extra)

    assert read(old) == read(revised)


def test_exclusive_export_of_aggregates(audit, tmp_path, monkeypatch, capsys):
    dest = tmp_path / "trade.json"
    monkeypatch.setattr(experiment, "audit", lambda: audit)
    experiment.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes()) == audit
    text = dest.read_text() + capsys.readouterr().out
    assert all(value not in text for value in ("qA000", "http.req.id", "frontend-", "not_causes"))
    with pytest.raises(FileExistsError):
        experiment.main(["--out", str(dest)])
