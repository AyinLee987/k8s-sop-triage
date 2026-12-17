import io
import json
from contextlib import redirect_stdout

import pytest

from experiments.log_sample import report_cases, report_status
from scripts import log_excerpt_view as terminal
from scripts import trajectory_review as cli
from triage import log_guide


def _example(fillers):
    err, done = report_cases._pair("req-a", "x" * 4500)
    return report_cases._record({1: err, 2: done}, fillers, "日志无 HTTP 500", specific=False, reverse=False)


@pytest.mark.parametrize("n,extra", [(3858, True), (3859, True), (3860, False)])
def test_last_line_includes_citation_and_one_lf_without_evicting_anything(n, extra):
    raw = _example({1: {"message": "x" * n}})
    prev, old = log_guide.locate(raw, include_status=False)
    note, rows = log_guide.locate(raw)
    assert note["extra"] == prev["extra"] + int(extra) == 1 + extra
    assert note["bytes"] == 22 + n + 215 * extra <= 4096
    assert note["entries"][:1] == prev["entries"] and rows[:1] == old
    assert (note["version"] == 2) == extra


def test_twenty_chosen_messages_use_the_entire_line_budget_even_with_spare_bytes():
    # The diverse pool includes both edges. Make the last hidden row new as well.
    raw = _example({i: {"message": "shape " + chr(65 + i)} for i in (*range(1, 20), 30)})
    note = log_guide.inspect(raw)
    assert note["extra"] == 20 and note["bytes"] < 2000
    assert note == log_guide.locate(raw, include_status=False)[0]


def test_real_batch_rendered_completion_cannot_expose_the_omitted_error(tmp_path):
    class Console(io.StringIO):
        def isatty(self):
            return True

    source = tmp_path / "trace.json"
    output = tmp_path / "out"
    cli.write(source, _example({}))
    cli.prepare(source, output, log_guide=True)
    (ticket,) = cli.read_response(output / "local/index.json")
    note = cli.read_response(output / "local" / ticket / "log_guide.json")
    assert note["bytes"] == 214
    text = log_guide.markdown(note)
    assert "仅 HTTP 500 完成行" in text and "不能证明" in text and "同请求错误与 5xx" not in text
    buf = Console()
    with redirect_stdout(buf):
        terminal.main([str(source), "--batch", str(output), "--ticket", ticket, "--entry", "1"])
    (line,) = buf.getvalue().splitlines()
    assert "status only" in line and "line=2" in line and "exclusion=1" in line
    assert "request complete" in line and "request error" not in line and "x" * 100 not in line


@pytest.mark.parametrize(
    "key,value", [("claim", True), ("claim", 0), ("measure", "paired_errors"), ("measure", None)]
)
def test_status_only_display_requires_exact_measure_and_exclusion(key, value):
    note = log_guide.inspect(_example({}))
    assert terminal._render(note["entries"][0] | {key: value}, ("private",)) is None


def test_exact_counterfactual_including_unsupported_cases(tmp_path, capsys, monkeypatch):
    dest = tmp_path / "trial.json"
    report_status.main(["--out", str(dest)])
    expected = {
        "cases": 100,
        "expected": 37,
        "protected": 43,
        "unsupported": 20,
        "extra_bytes": 428,
        "supplements": 2,
        "base_revised": 34,
        "current_revised": 36,
    }
    assert json.loads(capsys.readouterr().out) == json.loads(dest.read_bytes())["counts"] == expected
    monkeypatch.setattr(report_status, "audit", dict)
    with pytest.raises(FileExistsError):
        report_status.main(["--out", str(dest)])
    assert json.loads(dest.read_bytes())["counts"] == expected


def test_nineteen_messages_leave_room_for_one_status_row():
    raw = _example({i: {"message": "shape " + chr(65 + i)} for i in range(1, 21)})
    old, _ = log_guide.locate(raw, include_status=False)
    note = log_guide.inspect(raw)
    assert old["extra"] == 19 and note["extra"] == 20
    assert note["entries"][:-1] == old["entries"] and note["entries"][-1]["kind"] == "status"
