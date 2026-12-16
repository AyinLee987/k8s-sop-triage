"""Optional recurrence output must preserve the original action/evidence audit byte for byte."""

import json

import pytest
from test_coach_experiment_v2 import V2, tagged_v2
from test_coach_followup_cli import _write, _zero
from test_coach_recurrence import _bad, _logs
from test_log_arguments import SECRET

from scripts import coach_followup as cli
from triage import coach_experiment, coach_recurrence


def test_recurring_mistakes_are_a_separate_optional_denominator(tmp_path, capsys):
    path = _write(tmp_path, _logs([_bad()], [_bad(20)], [_bad(30)]))
    original = path.read_bytes()
    out = tmp_path / "new.json"
    base = cli.report(archive=path)
    args = ["--archive", str(path), "--out", str(out), "--recurrence"]
    assert cli.main(args) == 0
    saved = json.loads(out.read_bytes())
    recurrence = saved.pop("recurrence")
    assert saved == base
    assert base["summary"]["repeat_calls"] == base["summary"]["with_repeated_error"] == 0
    text = capsys.readouterr().out
    assert (
        json.loads(text)["recurrence"]
        == recurrence["summary"]
        == {
            "runs": 1,
            "with_hints": 1,
            "hints": 3,
            "with_recurrence": 1,
            "recurrent_calls": 2,
            "exact_latest": 0,
            "without_exact_predecessor": 2,
            "same_target_without_exact": 2,
            "by_target": {"same": 2},
            "by_code": {"log_unquoted": 2},
            "maximum_depth": 3,
        }
    )
    assert "checks" not in text
    assert SECRET not in text + out.read_text(encoding="utf8")
    assert path.read_bytes() == original
    with pytest.raises(SystemExit):
        cli.main(args)


def test_alternating_parameters_are_not_counted_as_entirely_new_on_return():
    raw = _logs([_bad()], [_bad(20)], [_bad()])
    view = coach_recurrence.inspect(raw)
    assert view["rows"][-1]["any_exact"] and not view["rows"][-1]["exact"]
    totals = coach_recurrence.summarize([view])
    assert totals["recurrent_calls"] == 2
    assert totals["without_exact_predecessor"] == 1


def test_no_links_between_investigations_or_parallel_siblings():
    single = coach_recurrence.inspect(_logs([_bad(), _bad()]))
    totals = coach_recurrence.summarize([single, single, coach_recurrence.inspect(_zero())])
    assert totals["with_hints"] == 2 and totals["hints"] == 4
    assert totals["with_recurrence"] == totals["recurrent_calls"] == 0
    assert totals["maximum_depth"] == 1
    assert coach_recurrence.summarize([coach_recurrence.inspect(_zero())])["maximum_depth"] == 0


def test_explicit_v2_can_be_combined_with_service_evidence(tmp_path, capsys):
    path = _write(tmp_path, tagged_v2(["table"], ["table"]))
    out = tmp_path / "run.json"
    args = ["--archive", str(path), "--out", str(out), "--recurrence", "--service-targets"]
    with pytest.raises(SystemExit):
        cli.main(args)
    assert not out.exists()
    capsys.readouterr()
    assert cli.main([*args, "--query-arguments"]) == 0
    data = json.loads(out.read_bytes())
    assert data["recurrence"]["summary"]["by_code"] == {"query_unquoted": 1}
    assert data["recurrence"]["summary"]["exact_latest"] == 1
    assert data["recurrence"]["summary"]["without_exact_predecessor"] == 0
    console = json.loads(capsys.readouterr().out)
    assert "service_targets" in console and console["mode"] == V2


def test_unassigned_and_unverified_inputs_do_not_release_private_details(tmp_path, capsys):
    raw = _logs([_bad()])
    raw.pop(coach_experiment.MODE)
    with pytest.raises(ValueError, match="^cannot verify coach recurrence$"):
        coach_recurrence.inspect(raw)
    path = _write(tmp_path, raw)
    out = tmp_path / "no.json"
    with pytest.raises(SystemExit):
        cli.main(["--archive", str(path), "--out", str(out), "--recurrence"])
    console = capsys.readouterr()
    assert not out.exists() and not console.out and SECRET not in console.err and str(path) not in console.err


def test_shared_later_replies_count_once_per_investigation():
    linked = {"call": 5, "evidence": "endpoint_partial"}
    none = {"call": 6, "evidence": "none"}
    check = {
        "rows": [
            {"call": 1, "evidence_state": "checked", "later": [linked]},
            {"call": 2, "evidence_state": "checked", "later": [linked, none]},
            {"call": 3, "evidence_state": "checked", "later": [linked]},
            {"call": 4, "evidence_state": "unsupported", "later": [none]},
        ]
    }
    view = {"rows": [{"call": n, "source": None if n == 1 else 1} for n in range(1, 5)]}
    assert cli._after_recurrence([check, check], [view, view]) == {
        "evidence_state": {"checked": 4, "unsupported": 2},
        "with_linked_reply": 4,
        "distinct_replies": 2,
    }


@pytest.mark.parametrize("variant", ["index", "iterate", "no_hints"])
def test_optional_endpoint_cross_check_preserves_all_previous_reports(tmp_path, capsys, variant):
    from test_coach_followup import _private, tag_history
    from test_endpoint_dispatch import SECOND, _bad
    from test_endpoint_retry import GUARDED, ITERATE, PARTIAL, query
    from test_tool_localization_query import _raw

    raw = {
        "index": tag_history(_raw([_bad()], [_bad(SECOND)])),
        "iterate": tag_history(_raw([query(PARTIAL, err=ITERATE)], [query(GUARDED, err=ITERATE)])),
        "no_hints": _zero(),
    }[variant]
    path = _write(tmp_path, raw)
    before = path.read_bytes()
    base = cli.report(archive=path, with_targets=True, recurrence=True)
    assert "endpoint_recurrence" not in base
    out = tmp_path / "checked.json"
    args = ["--archive", str(path), "--out", str(out), "--service-targets", "--endpoint-recurrence"]
    assert cli.main(args) == 0
    result = json.loads(out.read_bytes())
    checked = result.pop("endpoint_recurrence")
    console = capsys.readouterr().out
    _private(out.read_text(encoding="utf8") + console)
    assert result == base and path.read_bytes() == before
    assert json.loads(console)["endpoint_recurrence"] == checked["summary"]
    assert json.loads(console)["recurrence"] == base["recurrence"]["summary"]
    assert checked["summary"]["offers"] == checked["summary"]["confirmed_source"] == int(variant == "index")
    assert checked["summary"]["recurrent_hints"] == int(variant != "no_hints")
    assert checked["summary"]["slice_requests"] == 2 * int(variant != "no_hints")
    [trace] = checked["checks"]
    assert trace["run"] == path.stem
    if variant == "iterate":
        assert trace["rows"][0]["relation"] == "ambiguous_prior"
    with pytest.raises(SystemExit):
        cli.main(args)
