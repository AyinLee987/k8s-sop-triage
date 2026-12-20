"""No deployment or live log reads."""

import json
import subprocess
import sys

import pytest
from test_cart_write_preview import _review
from test_decision_previews import _run
from test_log_window_delta import ARGS_MS, BASE, WINDOW, line

from scripts import cart_write_filter_delivery as harness
from triage import cart_write_filter, log_filter_counts, log_window_delta


def test_copyable_fields_and_opt_in_cli():
    cmd = "triage/cart_write_filter.py"
    p = subprocess.run([sys.executable, "-B", "-I", "-S", cmd], capture_output=True, check=True, timeout=15)
    assert not p.stderr
    assert json.loads(p.stdout) == {"filter": cart_write_filter.COMPLETIONS, "exclude_filter": None}
    raw = json.dumps(_review()).encode()
    advice = _run(raw, "--evidence").stdout.decode()
    assert advice.count(cmd) == 1 and "不发查询" in advice and "失败单列" in advice
    assert cmd.encode() not in _run(raw, "--json", "--evidence").stdout
    assert cmd.encode() not in _run(raw).stdout


def test_only_exact_fixed_frontend_include_is_allowed():
    [(_label, case, _bounds), *rest] = list(harness.examples())
    args = {**ARGS_MS, **cart_write_filter.fields()}
    rows = [line(BASE + ms, v) for ms, v in case.rows]
    result = ([rows[0]], 1, False, False, 1, 0)
    info = log_window_delta.observe(rows, args, WINDOW, result)
    assert info["eligible"]["shared"] == 1 and not info["eligible"]["requested_only"]
    assert len(rest) == 6
    for changes in (
        {"pod_name": "cartservice-synthetic"},
        {"filter": case.include + "(?:)"},
        {"filter": case.include.upper()},
        {"exclude_filter": "noise"},
        {"exclude_filter": ""},
        {"filter": None, "exclude_filter": case.include},
    ):
        assert log_window_delta.observe(rows, {**args, **changes}, WINDOW, result) is None
    for invalid in (
        ([rows[1]], 1, False, False, 1, 0),
        ([rows[0]], 1, False, False, 2, 0),
        ([rows[0]], 1, True, False, 1, 0),
    ):
        assert log_window_delta.observe(rows, args, WINDOW, invalid) is None
    with pytest.raises(ValueError):
        log_filter_counts._matcher(case.include)


def test_do_not_confuse_status_with_membership():
    args = {**ARGS_MS, **cart_write_filter.fields()}
    rows = [line(BASE + ms, v) for ms, v in (harness._event(200), harness._event(1200, 500))]
    info = log_window_delta.observe(rows, args, WINDOW, ([rows[0]], 1, False, False, 0, 0))
    assert info["effect"] == "same_size_swap"
    assert "private" not in log_window_delta.describe(info)
