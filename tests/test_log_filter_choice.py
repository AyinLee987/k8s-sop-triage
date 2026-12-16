"""Independent row labels for six otherwise indistinguishable synthetic empty pages."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_log_stages import ARGS

from scripts import log_filter_choice as cli
from triage import log_filter_choice as choice


def _rows(case):
    return [SimpleNamespace(timestamp_ms=n, content=text) for n, text in case.rows]


@pytest.mark.parametrize("name,case", list(cli.examples()))
def test_six_cases_choose_the_minimal_text_changes_for_rows_with_known_clocks(name, case):
    params = {**ARGS, "filter": case.include, "exclude_filter": case.exclude, "limit": case.limit}
    rows = _rows(case)
    before = deepcopy((rows, params))
    item = choice.diagnose(rows, params, (0, 1000), ([], 0, False, False, 2, 1))
    assert item["check"] == name
    assert item["inside"] + item["outside"] + item["bypassed"] == 4 and item["unbounded"] == 0
    if name in ("window", "clock"):
        assert "groups" not in item and item["inside"] == 0
        assert item["bypassed"] == int(name == "clock")
    else:
        expected = {
            "include": int(name in ("include", "either")),
            "exclude": int(name in ("exclude", "either")),
            "joint": int(name == "both"),
        }
        assert item["groups"] == expected and item["inside"] == sum(expected.values())
    note = choice.describe(item)
    assert note and not any(x in note for x in ("error", "retry", "-60", params["pod_name"]))
    assert before == (rows, params)


def test_mixed_clocks_and_joint_loss_are_not_conflated():
    rows = [
        SimpleNamespace(timestamp_ms=n, content=text)
        for n, text in [(None, "error retry"), (250, "ok"), (300, "ok retry"), (None, "ok retry")]
    ]
    item = choice.diagnose(
        rows, {**ARGS, "filter": "error", "exclude_filter": "retry"}, (1, 500), ([], 0, False, False, 3, 1)
    )
    assert item["check"] == "include" and item["bypassed"] == 2
    assert item["groups"] == {"include": 1, "exclude": 0, "joint": 1}


def test_no_guess_on_opaque_or_unknown_inputs():
    params = {**ARGS, "filter": "X", "exclude_filter": "Y."}
    rows = [SimpleNamespace(timestamp_ms=10, content=text) for text in ("X Y!", "ok")]
    observed = choice.diagnose(rows, params, (0, 100), ([], 0, False, False, 1, 1))
    assert observed["check"] == "unknown" and "groups" not in observed
    assert choice.diagnose(rows, params, (0, 100), ([], 0, True, False, 1, 1)) is None
    assert choice.describe(None) == ""


def test_empty_source_and_unbounded_are_distinct():
    result = choice.diagnose([], ARGS, (0, 500), ([], 0, False, False, 0, 0))
    assert result["check"] == "source"
    row = SimpleNamespace(timestamp_ms=None, content="z")
    result = choice.diagnose([row], {**ARGS, "start_time": None}, None, ([], 0, False, False, 1, 0))
    assert result["check"] == "include" and result["unbounded"] == 1 and result["inside"] == 0
    assert "没有设置时间限制" in choice.describe(result)
    assert not choice.diagnose([row], ARGS, (0, 500), ([row], 1, False, False, 0, 0))
