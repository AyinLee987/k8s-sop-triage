import json
from copy import deepcopy
from dataclasses import replace

import pytest

from experiments.log_sample import report_replay as replay


@pytest.fixture(scope="module")
def bank():
    return {case.key: case for case in replay.report_cases.cases()}


@pytest.mark.parametrize(
    "key,proof",
    [
        ("joined.paired_errors", (2, (4, 7))),
        ("straddle.paired_errors", (1, (1, 31))),
        ("split.http_500", (1, (7,))),
        ("alternate.paired_errors", (1, (6, 7))),
        ("alternate.http_500", (1, (7,))),
        ("only_503.http_5xx", (1, (2,))),
    ],
)
def test_exact_displayed_witness_instead_of_the_original_first_match(bank, key, proof):
    raw = bank[key].raw
    before = deepcopy(raw)
    result = replay.evaluate(raw)
    view, edit = result["guide"]
    assert (edit.call, edit.lines) == proof
    assert view.size <= 4096 and len(view.extra) <= 20
    assert "至少有一笔" in edit.text and "待核实" in edit.text
    if key.endswith(".paired_errors"):
        assert "错误日志" in edit.text and "5xx" in edit.text
    if key.endswith(".http_500"):
        assert "HTTP 500" in edit.text
    if key.startswith("alternate."):
        assert result["full"][1].lines != edit.lines and "2 笔" in result["full"][1].text
    assert raw == before


@pytest.mark.parametrize(
    "key",
    [
        "split.paired_errors",
        "mixed_conflict.http_500",
        "duplicates_conflict.paired_errors",
        "only_503.http_500",
        "early.cause",
        "early.unsupported",
        "pod_other.paired_errors",
    ],
)
def test_do_not_change_a_different_scope_or_an_unrecognized_statement(bank, key):
    assert all(edit is None for _, edit in replay.evaluate(bank[key].raw).values())


def test_source_guard_has_more_information_than_the_displayed_tail(bank):
    good, bad = (bank[key + ".paired_errors"].raw for key in ("visible", "visible_conflict"))
    a, b = replay.evaluate(good)["tail"], replay.evaluate(bad)["tail"]

    def pages(raw):
        return [body.splitlines()[-10:] for body in replay.retained_requests.inspect(raw)[1]]

    assert a[0] == b[0] and pages(good) == pages(bad)
    assert a[1] and not b[1]


def test_round_trip_will_not_copy_a_hidden_citation_or_changed_claim(bank):
    raw = bank["early.paired_errors"].raw
    report = replay.trajectory.parse_report(raw)
    rows, *_ = replay.retained_requests.inspect(raw)
    results = replay.evaluate(raw)
    _, edit = results["full"]
    with pytest.raises(ValueError):
        replay._validate_revision(raw, report, edit, rows, results["tail"][0])
    with pytest.raises(ValueError):
        replay._validate_revision(
            raw, report, replace(edit, text=report["not_causes"][0]["why"]), rows, results["full"][0]
        )


def test_missing_complete_pair_stays_unresolved_under_every_bounded_policy(bank):
    results = replay.evaluate(bank["oversized_only.paired_errors"].raw)
    assert results["full"][1]
    assert all(not edit for mode, (_, edit) in results.items() if mode != "full")


def test_aggregate_only_and_closed_denominators(tmp_path, capsys, monkeypatch):
    out = tmp_path / "demo.json"
    replay.main(["--out", str(out)])
    data = json.loads(out.read_bytes())
    assert json.loads(capsys.readouterr().out) == data
    assert set(data["scores"]) == set(replay.MODES)
    for mode, hits in zip(replay.MODES, (7, 10, 31, 34, 37), strict=True):
        stats = data["scores"][mode]
        assert stats["revised"] == hits and stats["missed"] == 37 - hits
        assert stats["unchanged"] == 43 and stats["unsupported"] == 20
        assert stats["wrong_reference"] == stats["false_edits"] == stats["unsupported_edits"] == 0
        assert stats["opposites"] == 21
    assert "frontend" not in out.read_text() and "request" not in out.read_text()
    monkeypatch.setattr(replay, "audit", dict)
    with pytest.raises(FileExistsError):
        replay.main(["--out", str(out)])
    assert json.loads(out.read_bytes()) == data
