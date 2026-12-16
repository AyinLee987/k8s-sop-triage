"""The fault must be observed. Failed reads can include convincing partial output."""

import json

import pytest

from triage.kube import FakeRunner, KubeResult
from triage.lifecycle import EnvironmentError_, Lifecycle, StepLog

LOG = {"type": "logs_contain", "selector": "app=example", "text": "synthetic marker"}
SLOW = {"type": "slow_requests", "min_ms": 180, "count": 2, "since_confirm": True}
EMPTY = {"type": "service_endpoints_empty", "namespace": "example", "service": "cache"}
HTTP = {"type": "http_probe", "expect": "fail", "service": "web", "path": "/synthetic"}
REQUESTS = "\n".join(json.dumps({"phase": "request", "elapsed_ms": ms}) for ms in (175, 180, 192))


def _verify(check, reply, expected):
    runner = FakeRunner(lambda _: reply)
    lifecycle = Lifecycle(runner, "lab", "/synthetic", poll_interval=0)
    ok, _ = lifecycle._check(check)
    assert ok is expected
    log = StepLog()
    scenario = {"confirm": {"timeout_s": 0, "checks": [check]}}
    if expected:
        lifecycle.confirm(scenario, log)
    else:
        with pytest.raises(EnvironmentError_):
            lifecycle.confirm(scenario, log)
    assert [(row["phase"], row["ok"]) for row in log.entries] == [("confirm", expected)]
    assert len(runner.calls) == 2
    return runner.calls[-1]


@pytest.mark.parametrize(
    "stderr,code,timed_out",
    [
        ("Error from server (Forbidden)", 1, False),
        ("deadline exceeded", -1, True),
        ("read failed on a second pod", 1, False),
    ],
)
@pytest.mark.parametrize(
    "check,partial",
    [(LOG, LOG["text"]), (SLOW, REQUESTS), (EMPTY, '{"items":[]}')],
    ids=["matching_log", "two_slow_requests", "empty_list"],
)
def test_failed_command_cannot_confirm_even_with_matching_stdout(check, partial, stderr, code, timed_out):
    _verify(check, KubeResult(False, partial, stderr, code, timed_out), False)


@pytest.mark.parametrize(
    "check,body,expected",
    [
        (LOG, "prefix " + LOG["text"], True),
        (LOG, "healthy", False),
        (SLOW, REQUESTS, True),
        (SLOW, REQUESTS.rsplit("\n", 1)[0], False),
    ],
)
def test_successful_log_reads_still_require_the_requested_evidence(check, body, expected):
    command = _verify(check, KubeResult(True, body), expected)
    assert command[2] == "logs"
    if check == SLOW:
        assert any(arg.startswith("--since-time=") for arg in command)


def _slice(*values):
    return {"endpoints": [{"conditions": {"ready": value}} for value in values]}


@pytest.mark.parametrize(
    "items,expected",
    [
        ([], True),
        ([_slice()], True),
        ([_slice(False), _slice(False, False)], True),
        ([_slice(False), _slice(True)], False),
        ([_slice(True, False)], False),
    ],
)
def test_verified_endpoint_counts_across_slices(items, expected):
    command = _verify(EMPTY, KubeResult(True, json.dumps({"items": items})), expected)
    assert command[:4] == ["-n", "example", "get", "endpointslices"]
    assert "kubernetes.io/service-name=cache" in command


@pytest.mark.parametrize(
    "body",
    [
        "{",
        "null",
        "[]",
        "{}",
        '{"items":[],"items":[]}',
        '{"items":null}',
        '{"items":{}}',
        '{"items":[null]}',
        '{"items":[{}]}',
        '{"items":[{"endpoints":null}]}',
        '{"items":[{"endpoints":{}}]}',
    ],
)
def test_unreadable_slice_list_is_insufficient_evidence(body):
    _verify(EMPTY, KubeResult(True, body), False)


@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        {},
        {"conditions": None},
        {"conditions": {}},
        {"conditions": []},
        *({"conditions": {"ready": value}} for value in (None, 0, 1, "false", [])),
    ],
)
def test_one_unknown_endpoint_invalidates_an_apparently_empty_set(endpoint):
    body = {"items": [_slice(False), {"endpoints": [endpoint]}]}
    _verify(EMPTY, KubeResult(True, json.dumps(body)), False)


@pytest.mark.parametrize(
    "reply",
    [
        KubeResult(True, "healthy"),
        KubeResult(False, "", "kubectl not found on PATH", 127),
        KubeResult(False, "", "Unable to connect to the server: connection refused", 1),
        KubeResult(False, "", "x509: certificate signed by unknown authority", 1),
        KubeResult(False, "", "Error from server (Forbidden): cannot get services/proxy", 1),
        KubeResult(False, "", "Error from server (Unauthorized)", 1),
        KubeResult(False, "", "Error from server (Timeout)", 1),
        KubeResult(False, "", "Error from server (InternalError)", -1, timed_out=True),
        KubeResult(False, "", "timed out", -1, timed_out=True),
        KubeResult(False, "", "", 1),
    ],
)
def test_failed_service_probe_requires_evidence_from_the_service_proxy(reply):
    _verify(HTTP, reply, False)


@pytest.mark.parametrize("reason", ["InternalError", "ServiceUnavailable"])
def test_expected_service_proxy_errors_confirm_the_fault(reason):
    reply = KubeResult(False, "", f"Error from server ({reason})", 1)
    assert _verify(HTTP, reply, True) == [
        "get",
        "--raw",
        "/api/v1/namespaces/lab/services/web:80/proxy/synthetic",
    ]


@pytest.mark.parametrize(
    "item",
    [
        {"metadata": {"namespace": "elsewhere"}},
        {"metadata": {"labels": {"kubernetes.io/service-name": "other"}}},
        {"metadata": "invalid"},
        {"kind": "Pod"},
    ],
)
def test_unrelated_slices_do_not_authorize_an_outage(item):
    body = json.dumps({"items": [{**item, **_slice(False)}]})
    _verify(EMPTY, KubeResult(True, body), False)


@pytest.mark.parametrize(
    "value",
    ["NaN", "Infinity", "1e400", "true", "null", "[]", "{}", "-1", '"not a number"', '0, "elapsed_ms":999'],
)
def test_invalid_durations_do_not_contribute_to_any_log_count(value):
    body = '{"phase":"request","elapsed_ms":' + value + "}"
    _verify({**SLOW, "count": 1, "min_ms": 0}, KubeResult(True, body), False)


def test_log_count_keeps_valid_adjacent_samples_and_supports_custom_fields():
    lines = [
        '{"kind":"event","latency":400}',
        '{"kind":"request","latency":false}',
        '{"kind":"request","latency":180}',
        "bad-json",
        '{"kind":"request","latency":"181.5"}',
    ]
    check = {**SLOW, "field": "latency", "match": {"kind": "request"}}
    _verify(check, KubeResult(True, "\n".join(lines)), True)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Warning: deprecated option\nError from server (ServiceUnavailable): upstream failure", True),
        ("Error from server (InternalError): server details", True),
        ("Error from server (Forbidden): Error from server (ServiceUnavailable)", False),
        ("error: access failed\nError from server (InternalError)", False),
        ("Error from server (ServiceUnavailable)Unexpected", False),
        ("Error from server (TooManyRequests): retry later", False),
    ],
)
def test_service_errors_must_be_distinct_from_other_errors(message, expected):
    reply = KubeResult(False, "", message, 1)
    _verify(HTTP, reply, expected)
    _, detail = Lifecycle(FakeRunner(lambda _: reply), "lab", "/synthetic")._check(HTTP)
    assert message not in detail and "server details" not in detail


def test_check_can_recover_when_a_later_poll_has_complete_evidence():
    replies = iter([KubeResult(False, LOG["text"], "partial", 1), KubeResult(True, LOG["text"])])
    fake = FakeRunner(lambda _: next(replies))
    lc = Lifecycle(fake, "lab", "/synthetic", poll_interval=0)
    log = StepLog()
    lc.confirm({"confirm": {"timeout_s": 2, "checks": [LOG]}}, log)
    assert len(fake.calls) == 2 and log.entries[-1]["ok"]
