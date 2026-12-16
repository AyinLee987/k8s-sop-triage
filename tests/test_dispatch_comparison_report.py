"""Join run-level labels only after the synthetic request decisions have been fixed."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_dispatch_comparison import _mixed

from scripts import dispatch_comparison as comparison
from scripts import dispatch_review as cli


def _row(number, early, late):
    return {
        "issued": number,
        "call": 3 - number,
        "before": "table_columns" if early else None,
        "after": "columns" if late else None,
        "preview": early,
        "tokens_once": 2,
        "exposure": 4,
        "status": "success",
    }


def _cohort():
    left, right, both = _row(1, True, False), _row(2, False, True), _row(1, True, True)
    groups = ([left, right], [both], [], [left], [right])
    runs = {n: {"requests": 2, "rows": deepcopy(rows), "tools": "verified"} for n, rows in enumerate(groups)}
    labels = {n: {"passed": n in (0, 4)} for n in runs}
    return runs, labels


def test_same_run_does_not_mean_same_call_and_cost_is_counted_once():
    runs, labels = _cohort()
    original = deepcopy((runs, labels))
    report = comparison.summarize(runs, labels)
    assert (runs, labels) == original
    assert report["requests"] == 10
    totals = report["calls"]["either"]
    assert totals == {
        "requests": 5,
        "previews": 3,
        "outer_status": {"success": 5},
        "tokens_once": 10,
        "exposure": 20,
    }
    coverage = report["coverage"]
    assert coverage["both_on_request"] == {"runs": 1, "passed": 0, "failed": 1}
    assert coverage["both_in_run"] == {"runs": 2, "passed": 1, "failed": 1}
    assert coverage["either"] == {"runs": 4, "passed": 2, "failed": 2}
    assert coverage["neither"] == {"runs": 1, "passed": 0, "failed": 1}
    assert coverage["previews"] == coverage["before"]
    assert coverage["after"] == {"runs": 3, "passed": 2, "failed": 1}
    for label in labels.values():
        label["passed"] = not label["passed"]
    flipped = comparison.summarize(runs, labels)
    assert report["calls"] == flipped["calls"]
    assert coverage["neither"]["failed"] == flipped["coverage"]["neither"]["passed"]


@pytest.mark.parametrize(
    "damage", ["missing", "extra", "numeric", "duplicate_id", "duplicate_index", "neither"]
)
def test_invalid_labels_and_ambiguous_joins_do_not_enter_totals(damage):
    runs, labels = _cohort()
    if damage == "missing":
        labels.pop(0)
    elif damage == "extra":
        labels[7] = {"passed": True}
    elif damage == "numeric":
        labels[0]["passed"] = 1
    elif damage == "neither":
        runs[0]["rows"][1]["after"] = None
    else:
        runs[0]["rows"][1]["issued" if damage == "duplicate_id" else "call"] = (
            1 if damage == "duplicate_id" else 2
        )
    with pytest.raises(ValueError):
        comparison.summarize(runs, labels)


def test_compare_only_opens_labels_after_checking_all_bytes(tmp_path, monkeypatch, capsys):
    names = ("FL04-r3.json", "FL05-r1.json")
    monkeypatch.setattr(comparison.trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(comparison.trajectory_cost, "FILES", names)
    expected = {}
    for i, name in enumerate(names):
        payload = json.dumps(_mixed(successful=bool(i))).encode()
        expected[name] = sha256(payload).hexdigest()
        (tmp_path / name).write_bytes(payload)
    events = []
    real = comparison.audit

    def check(raw):
        events.append("run")
        return real(raw)

    def load(runs, digests, *, verify_snapshot):
        assert events == ["run", "run"] and set(runs) == set(names)
        assert verify_snapshot is True and digests == expected
        events.append("labels")
        return {n: {"passed": False} for n in names}, {}

    monkeypatch.setattr(comparison, "audit", check)
    monkeypatch.setattr(comparison.review_queue_audit, "checked_grades", load)
    args = ["--learn", "--compare-replies"]
    assert cli.main(args + ["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["coverage"]["all"]["failed"] == 2 and data["requests"] == 12
    assert data["calls"]["both"]["requests"] == 1 and events[-1] == "labels"
    events.clear()
    assert cli.main(args) == 0
    rendered = capsys.readouterr().out
    assert rendered == comparison.render(data) + "\n" and "没有改动请求" in rendered
    events.clear()
    (tmp_path / names[1]).write_text("{}", encoding="utf8")
    with pytest.raises(SystemExit):
        cli.main(args + ["--json"])
    assert events == ["run", "run"] and not capsys.readouterr().out


@pytest.mark.parametrize("args", [["--stdin"], ["--run", "FL04-r3"], ["--learn", "--turn", "1"]])
def test_does_not_join_subset_or_external_inputs_with_grades(args, monkeypatch, capsys):
    monkeypatch.setattr(comparison, "collect", lambda: pytest.fail("no cohort read"))
    with pytest.raises(SystemExit) as error:
        cli.main([*args, "--compare-replies"])
    assert error.value.code == 2 and not capsys.readouterr().out
