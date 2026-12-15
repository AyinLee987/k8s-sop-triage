"""No native binary, network, user data or cluster is needed for these runner checks."""

import json
import re
from unittest.mock import Mock

import pytest

from monitoring.logql import check
from monitoring.logql.local_loki import QueryError, configure


def test_local_loki_is_loopback_only_and_uses_native_series_limit():
    cfg = configure("/tmp/synthetic", 11432, 11433)
    assert cfg["analytics"] == {"reporting_enabled": False}
    assert "ruler" not in cfg
    assert cfg["server"]["http_listen_address"] == cfg["server"]["grpc_listen_address"] == "127.0.0.1"
    assert cfg["memberlist"]["bind_addr"] == ["127.0.0.1"]
    assert cfg["common"]["instance_addr"] == "127.0.0.1"
    assert cfg["common"]["ring"]["kvstore"]["store"] == "inmemory"
    assert set(cfg["common"]["storage"]) == {"filesystem"}
    assert "limits_config" not in cfg


def test_current_rules_are_queried_directly_with_separate_historical_controls():
    rules = check.expressions()
    compared = check.queries(rules)
    for current, baseline, name in (
        ("segmented", "errors", check.SERVER),
        ("slow_guard", "slow", check.SLOW),
        ("checkout_guard", "checkout", check.CHECKOUT),
    ):
        assert compared[current] == rules[name]
        assert compared[baseline] != rules[name]
    assert "http_resp_status >= 500" in compared["errors"]
    assert "| unwrap http_resp_took_ms [5m]" in compared["checkout"]
    assert "__error__" not in compared["slow"]


def test_current_rules_filter_after_conversion_without_request_id_grouping():
    filtered = {k: " ".join(expr.split()) for k, expr in check.expressions().items()}
    assert "http_req_id" not in "".join(filtered.values())
    for expr in filtered.values():
        assert expr.count("b05e0001-.*") == expr.count("| json")
        assert expr.count("00000000-0000-4000-8000-00000000a00[12]") == expr.count("| json")
    assert filtered[check.SLOW].count('| __error__="" [2m]') == 2
    assert filtered[check.SLOW].count('http_resp_status =~ "[2-5][0-9]{2}"') == 2
    assert '| unwrap http_resp_took_ms | __error__="" [5m]' in filtered[check.CHECKOUT]
    assert '(http_req_path!="/cart/checkout" or http_resp_status!="500")' in filtered[check.SERVER]
    assert 'http_resp_status="500" | http_req_path="/cart/checkout"' in filtered[check.SERVER]
    assert 'message="request error"' in filtered[check.SERVER]
    assert filtered[check.SERVER].count('| __error__="" [5m]') == 3


def _cohorts(expr):
    """Read only the path and session exclusions. Native Loki evaluates the full queries."""
    for stream in expr.split("| json")[1:]:
        filters = re.split(r"\[[25]m\]", stream, maxsplit=1)[0]
        [sessions] = re.findall(r'\| session !~ "([^"]+)"', filters)
        paths = re.findall(r'\| http_req_path!="([^"]+)"', filters)
        yield paths, sessions


def _kept(rows, cohort):
    paths, sessions = cohort
    return [
        r for r in rows
        if r.get("http.req.path") not in paths and not re.fullmatch(sessions, r.get("session", ""))
    ]


def test_health_path_or_either_exact_cookie_excludes_each_user_pipeline():
    queries = check.queries(check.expressions())
    cases = check.examples()
    keep = cases["health_lookalikes"] + [{"http.req.path": "/"}]
    drop = [
        {"http.req.path": "/_healthz"},
        {"http.req.path": "/", "session": "x-readiness-probe"},
        {"http.req.path": "/", "session": "x-liveness-probe"},
        *cases["health_path"], *cases["health_session"], *cases["probe"], *cases["ambient"],
    ]
    for name, n in (("slow_guard", 2), ("checkout_guard", 1), ("segmented", 3), ("keyed", 3), ("malformed", 1)):
        cohorts = list(_cohorts(queries[name]))
        assert len(cohorts) == n
        for cohort in cohorts:
            assert cohort[0] == ["/_healthz"]
            assert _kept(drop + keep, cohort) == keep


def test_one_readiness_check_no_longer_dilutes_the_slow_fraction():
    cases = check.examples()
    queries = check.queries(check.expressions())
    rows = cases["health_threshold"]
    assert rows[:-1] == cases["just_over_5pct"]
    assert rows[-1]["http.req.path"] == "/_healthz"
    assert rows[-1]["session"] == "x-readiness-probe"
    observed = {}
    for name, total in (("slow", 20), ("slow_guard", 19)):
        numerator, denominator = _cohorts(queries[name])
        slow = [r for r in _kept(rows, numerator) if r["http.resp.took_ms"] >= 180]
        users = _kept(rows, denominator)
        assert len(slow) == 1 and len(users) == total
        assert queries[name].strip().endswith("> 0.05")
        fraction = len(slow) / len(users)
        if fraction > 0.05:
            observed[name] = fraction
    assert observed == check.expected()["health_threshold"] == {"slow_guard": 1 / 19}


def test_scenarios_include_failure_boundaries_and_known_limits():
    cases, expected = check.examples(), check.expected()
    assert set(cases) == set(expected)
    assert len(cases["scale_500"]) == 500
    assert len({r["http.req.id"] for r in cases["scale_501"]}) == 501
    assert len(cases["scale_rejection"]) == 2003
    assert expected["scale_501"] == {"errors": 501, "segmented": 501, "keyed": "series_limit"}
    assert expected["duplicate_rejection"] == {"segmented": 3, "keyed": 3}
    assert expected["samepath"] == {"keyed": 3}
    assert expected["bad_json_full"]["segmented"] == 3
    assert expected["bad_json_full"]["malformed"] == 1
    assert expected["bad_mixed"]["checkout_guard"] == 501
    keys = check.queries(check.expressions()).keys()
    for name, row in expected.items():
        assert row.keys() <= keys, name
        for key in ("segmented", "slow_guard", "checkout_guard", "malformed"):
            assert not isinstance(row.get(key), str), name


def test_load_encodes_distinct_windows_and_checks_every_sample_count():
    local = Mock()
    local.query.side_effect = [[2], [], [1]]
    cases = {"a": [check.completed("a")] * 2, "empty": [], "broken": ['{"message":']}
    stamps = check.load(local, cases)
    assert local.push.call_count == 2
    rows = local.push.call_args_list[0].args[0]
    assert int(rows[0][0]) < int(rows[1][0]) < stamps["a"]
    assert json.loads(rows[0][1]) == cases["a"][0]
    assert local.push.call_args_list[1].args[0][0][1] == cases["broken"][0]
    assert stamps["a"] + 300 * 10**9 < stamps["empty"] < stamps["broken"] - 300 * 10**9
    local.query.side_effect = [[]]
    with pytest.raises(RuntimeError, match="expected 2 lines"):
        check.load(local, cases)


def test_measure_distinguishes_silence_from_zero_limits_and_unexpected_failures():
    local = Mock()
    local.query.side_effect = [
        [],
        [0],
        [1, 2],
        QueryError("400 maximum number of series (500) reached"),
        QueryError("400 parse error"),
        QueryError("500 pipeline error: 'JSONParserErr'"),
    ]
    assert check.measure(local, "q", 1) is None
    assert check.measure(local, "q", 1) == 0
    with pytest.raises(ValueError, match="extra series"):
        check.measure(local, "q", 1)
    assert check.measure(local, "q", 1) == "series_limit"
    for _ in range(2):
        with pytest.raises(QueryError):
            check.measure(local, "q", 1)


@pytest.mark.parametrize("flag", ["--print-current", "--print-candidates"])
def test_print_current_does_not_start_loki(monkeypatch, capsys, flag):
    def unexpected_start(*args):
        raise AssertionError("must not launch anything when printing candidates")

    monkeypatch.setattr(check, "local_loki", unexpected_start)
    monkeypatch.setattr("sys.argv", ["check", flag])
    check.main()
    assert json.loads(capsys.readouterr().out) == check.expressions()
