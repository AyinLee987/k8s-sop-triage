"""Match one direct gRPC event projection and distinguish windows from visible business times."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from test_catalog_coach import _exchange
from test_currency_timing import currency
from test_series_followup import _page

from triage import currency_probe as check

_POD = "currencyservice-123abc456-qpwd5"
_HOST = "192.0.2.41"
_MESSAGE = f'timeout: failed to connect service "{_HOST}:7000" within 1s: context deadline exceeded'
_LINE = f"2027-02-03T03:04:06Z Warning Unhealthy {_POD} Readiness probe failed: {_MESSAGE} 3"
_FIELDS = "WHEN:.lastTimestamp,TYPE:.type,WHY:.reason,OBJECT:.involvedObject.name,MSG:.message,N:.count"


def exchange(tool, cid, args, body):
    request = {"role": "assistant", "tool_calls": [{"id": cid, "function": {"name": tool}}]}
    reply = {"role": "tool", "name": tool, "tool_call_id": cid}
    _exchange(request, reply, args, body)
    return [request, reply]


def events(
    *rows, cid="private-event", fields=_FIELDS, namespace="boutique", changes=None, field=None, label=None
):
    args = {
        "kind": "events",
        "namespace": namespace,
        "columns": fields,
        "field_selector": field,
        "label_selector": label,
        "filter_pattern": None,
    }
    entries = list(rows) or [_LINE]
    data = {
        "scope": {"namespace": namespace, "field_selector": field, "label_selector": label},
        "header": " ".join(part.split(":")[0] for part in fields.split(",")),
        "count": len(entries),
        "rows": entries,
        "stderr": None,
        "notes": [],
    }
    data.update(changes or {})
    return exchange("kubernetes_tabular_query", cid, args, json.dumps(data))


def logs(*ms, warning=False, cid="private-log", **opts):
    rows = [dict(currency(t), hostname=_POD) for t in ms]
    if warning:
        rows = [{"message": "warning: private-runtime"}]
    args = {
        "pod_name": _POD,
        "start_time": "2027-02-03T03:04:00Z",
        "end_time": "2027-02-03T03:05:00Z",
        "limit": len(rows),
        "filter": None,
        "exclude_filter": None,
    }
    args.update(opts)
    params, body = _page(*rows, **args)
    return exchange("fetch_pod_logs", cid, params, body)


def pending(**changes):
    claim = {
        "role": "primary",
        "object": "boutique/pod/" + _POD,
        "mechanism": "app",
        "cause": "请求出现约 200ms 停顿",
        "evidence": ["其他", _MESSAGE],
        "alternatives": [{"mechanism": "network"}],
    }
    claim.update(changes)
    return {
        "role": "assistant",
        "content": json.dumps({"root_causes": [claim], "not_causes": [], "unexplained": []}),
    }


def test_probe_type_and_port_match_the_pinned_deployment():
    source = Path("boutique/kubernetes-manifests-v0.10.3.yaml")
    (deployment,) = (
        d
        for d in yaml.safe_load_all(source.read_text(encoding="utf8"))
        if d and d.get("kind") == "Deployment" and d["metadata"]["name"] == "currencyservice"
    )
    (server,) = (c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "server")
    for name in ("livenessProbe", "readinessProbe"):
        assert server[name]["grpc"]["port"] == 7000


def test_dial_review_is_a_question_and_does_not_emit_endpoints_or_counts_as_incidents():
    h = [*events(), *logs(0, 1000, 2000)]
    decision = pending()
    before = deepcopy([h, decision])
    note = check.review(h, decision)
    assert note["field"] == "root_causes.0.mechanism" and note["basis"] == "root_causes.0.evidence.1"
    assert note["state"] == "check_only" and note["phase"] == "dial" and note["turn"] == 3
    assert note["observations"] == [
        {
            "issued": 1,
            "turn": 1,
            "visible_from": 2,
            "returned": 1,
            "probe": "readiness",
            "row": 1,
            "coverage": "page_span",
        }
    ]
    assert note["windows"] == [{"issued": 2, "turn": 2, "visible_from": 3, "returned": 2, "business": True}]
    assert [h, decision] == before
    text = check.describe(note)
    assert "建立连接" in text and "不能据此确认丢包" in text and "时钟" in text
    assert all(
        x not in repr(note) + text
        for x in (_POD, _HOST, "private", "2027-", "probe failed", "7000", "currencyservice")
    )
    assert check.describe(None) == ""


@pytest.mark.parametrize(
    "extra,state",
    [
        ([], "no_window"),
        (logs(warning=True), "query_only"),
        (logs(0, 999), "query_only"),
        (logs(1050, 2100), "partial_span"),
        (logs(1000, 1999), "partial_span"),
        (logs(1000, 2000), "page_span"),
        (logs(0, 500, end_time="2027-02-03T03:04:06Z"), "outside"),
        (logs(0, 500, end_time="2027-02-03T03:04:06.5Z"), "partial_query"),
        (logs(0, 500, pod_name=_POD + "x"), "no_window"),
    ],
)
def test_last_observation_second_and_window_coverage_are_different(extra, state):
    note = check.review([*events(), *extra], pending())
    assert note["observations"][0]["coverage"] == state


@pytest.mark.parametrize(
    "old,new",
    [
        (_POD, _POD + "x"),
        ("Warning", "Normal"),
        ("Unhealthy", "Healthy"),
        ("Readiness", "Startup"),
        (":7000", ":5000"),
        ("within 1s", "within 10s"),
        (_HOST, "192.0.2.123"),
        (_HOST, "2001:db8::1"),
        ("03:04:06Z", "03:04:06"),
        ("03:04:06Z", "03:04:06.900Z"),
        ("03:04:06Z", "03:64:01Z"),
        ("exceeded 3", "exceeded 0"),
        ("exceeded 3", "exceeded 3 private"),
        (_MESSAGE, "timeout: health rpc did not complete within 1s"),
        (_MESSAGE, "error: health rpc probe failed: context deadline exceeded"),
        (_MESSAGE, "connection refused"),
        (_MESSAGE, "HTTP probe failed with statuscode: 503"),
        (_MESSAGE, "SERVING"),
        (_MESSAGE, "NOT_SERVING"),
        (_MESSAGE, "UNKNOWN"),
        (_MESSAGE, "dial tcp timed out"),
        ("timeout:", "error:"),
        ("probe failed:", "probe failed: unrelated"),
        ("connect service", "connect\nservice"),
    ],
)
def test_different_probe_deadline_target_or_untrusted_cell_is_not_this_evidence(old, new):
    assert old in _LINE
    assert not check.review(events(_LINE.replace(old, new)), pending())


@pytest.mark.parametrize(
    "args",
    [
        {"fields": _FIELDS.replace(".involvedObject.name", ".metadata.name")},
        {"fields": _FIELDS.replace(".lastTimestamp", ".metadata.creationTimestamp")},
        {"fields": _FIELDS.replace(".message", ".metadata.annotations.note")},
        {"fields": _FIELDS.replace("TYPE:", "MSG:")},
        {"namespace": "other"},
        {"changes": {"count": True}},
        {"changes": {"count": 2}},
        {"changes": {"notes": ["truncated"]}},
        {"changes": {"stderr": "warning"}},
        {"changes": {"scope": {"namespace": "boutique"}}},
    ],
)
def test_headers_do_not_certify_values_without_direct_fields_and_a_valid_scope(args):
    assert check.review(events(**args), pending()) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"mechanism": "unknown"},
        {"mechanism": "network"},
        {"role": "secondary"},
        {"object": "currencyservice"},
        {"object": "other/pod/" + _POD},
        {"object": "boutique/pod/" + _POD + "z"},
        {"evidence": []},
        {"evidence": [_MESSAGE, _MESSAGE]},
        {"evidence": ["假设 " + _MESSAGE]},
        {"evidence": [_MESSAGE + "，撤回"]},
        {"evidence": [_MESSAGE.replace(_HOST, "192.0.2.5")]},
        {"evidence": [_MESSAGE.replace("7000", "70000")]},
        {"evidence": [_MESSAGE.replace("1s", "10s")]},
        {"evidence": [_MESSAGE + "。另有 192.0.2.32:7000"]},
        {"evidence": [_MESSAGE + "。另有 " + _POD + "1"]},
        {"evidence": ["约 200ms 停顿，可能发生了重传"]},
        {"evidence": ["超时，连接未建立"]},
    ],
)
def test_no_rewrite_or_warning_from_an_unrelated_claim(changes):
    assert check.review(events(), pending(**changes)) is None


def test_duplicate_observations_are_not_independent_failures():
    second = _LINE.replace("Readiness", "Liveness")
    first = events(_LINE, second)
    repeated = events(_LINE.removesuffix("3") + "13", cid="later")
    note = check.review([*first, *repeated], pending())
    assert note["event_rows"] == 3
    assert [(e["probe"], e["issued"], e["row"]) for e in note["observations"]] == [
        ("readiness", 1, 1),
        ("liveness", 1, 2),
    ]
    conflicting = events(_LINE.replace(_HOST, "192.0.2.99"), cid="other")
    assert check.review([*first, *conflicting], pending()) is None
    assert check.review([*conflicting, *first], pending()) is None


def test_two_reply_orders_preserve_issued_positions():
    e = events()
    l = logs(0, 2300)
    assistant = {"role": "assistant", "tool_calls": [e[0]["tool_calls"][0], l[0]["tool_calls"][0]]}
    for a, b in ((e, l), (l, e)):
        assert check.review([assistant, a[1]], pending()) is None
        result = check.review([assistant, a[1], b[1]], pending())
        event = result["observations"][0]
        assert result["turn"] == event["visible_from"] == 2
        assert event["issued"] == 1 and event["returned"] == (1 if a is e else 2)


@pytest.mark.parametrize(
    "bad", ["pause", "status", "echo", "suffix", "name", "provider", "role", "mixed", "extra", "pending"]
)
def test_invalid_history_or_pending_cannot_trigger(bad):
    e, p = events(), pending()
    if bad == "pause":
        e[-1]["pending_approval"] = True
    if bad == "status":
        e[-1]["status"] = "error"
    if bad == "echo":
        e[-1]["content"] = e[-1]["content"].replace("boutique", "other", 1)
    if bad == "suffix":
        e[-1]["content"] += "{}"
    if bad == "name":
        e[-1]["name"] = "kubernetes_count"
    if bad == "provider":
        p["provider_specific_fields"] = {"refusal": "private"}
    if bad == "role":
        p["role"] = "user"
    if bad == "mixed":
        e += [{"role": "user", "content": "next"}, *logs(0, 2300)]
    if bad == "extra":
        p["metadata"] = "private"
    if bad == "pending":
        p["tool_calls"] = [{}]
    assert not check.review(e, p)


_LIVE = _LINE.replace("Readiness", "Liveness").replace("04:06Z", "04:08Z").removesuffix("3") + "7"
_READY_MARK = "Readiness 失败×3（至 03:04:06）"
_LIVE_MARK = "Liveness 失败×7（至 03:04:08）"


def _cite(*parts):
    return pending(evidence=[" ".join([*parts, _MESSAGE])])


@pytest.mark.parametrize("kind", ["Readiness", "readiness", "就绪探针", "Liveness", "存活探针", "活性探针"])
def test_only_the_proper_kind_can_support_a_typed_citation(kind):
    is_live = kind in ("Liveness", "存活探针", "活性探针")
    decision = _cite(kind, "probe failed:")
    assert not check.review(events(_LINE if is_live else _LIVE), decision)
    for rows in [(_LIVE, _LINE), (_LINE, _LIVE)]:
        result = check.review(events(*rows), decision)
        assert result["matched_by"] == "kind" and result["event_rows"] == 1
        assert result["observations"][0]["row"] == 1 + rows.index(_LIVE if is_live else _LINE)
        assert "只按引用的探针类型" in check.describe(result)


@pytest.mark.parametrize(
    "mark",
    [
        "Startup probe failed:",
        "启动探针",
        "Other probe failed:",
        "Liveness",
        "Readiness Readiness",
        "Readiness 失败×4（至 03:04:06）",
        "Readiness 失败×3（至 03:04:07）",
        "Readiness 失败×3",
        "Readiness 失败×3（至 03:04:06.1）",
        "Readiness 失败×3（至 03:04:06Z）",
        "Readiness 失败×3（至 03:04:06） UTC",
        "Readiness 失败×3（至 03:04:06)",
        "Readiness 失败×3（至 27:04:06）",
        "Readiness 失败×03（至 03:04:06）",
        "Readiness 失败×0（至 03:04:06）",
        _READY_MARK + " Liveness",
        _READY_MARK + " 另外 03:04:08",
        "2027-02-03T03:04:06Z",
        "03:04:06",
        "namespace=other",
        "命名空间为other-1",
        "命名空间为other",
        "命名空间是 other",
        "命名空间：other",
        "other 命名空间",
        "UID=a",
        "other/pod/" + _POD,
        "otherboutique/pod/" + _POD,
        "checkoutservice-123abc456-qpwd5",
        "checkoutservice",
        "worker-123abc456-qpwds",
    ],
)
def test_explicit_but_conflicting_or_incomplete_qualifier_never_falls_back_to_the_address(mark):
    assert not check.review(events(), _cite(mark))


@pytest.mark.parametrize("prefix", ["", _POD, "boutique/pod/" + _POD])
def test_clocks_and_counts_bind_to_their_own_rows_and_suppress_old_pages(prefix):
    old = events(_LINE.replace("04:06Z", "04:05Z"), _LIVE.removesuffix("7") + "2", cid="old")
    fresh = events(_LIVE, _LINE)
    decision = _cite(prefix, _LIVE_MARK, _READY_MARK)
    assert not check.review(old, decision)
    assert not check.review(events(_LINE), decision)
    for history, pos in [([*old, *fresh], 2), ([*fresh, *old], 1)]:
        result = check.review(history, decision)
        assert result["matched_by"] == "count_clock" and result["event_rows"] == 2
        assert [(o["issued"], o["row"], o["probe"]) for o in result["observations"]] == [
            (pos, 1, "liveness"),
            (pos, 2, "readiness"),
        ]
        assert "累计数" in check.describe(result) and "时区" in check.describe(result)
        assert "03:04:" not in repr(result) + check.describe(result)
    wrong = _cite(prefix, _READY_MARK.replace("04:06", "04:08"), _LIVE_MARK.replace("04:08", "04:06"))
    assert not check.review(fresh, wrong)
    assert not check.review(fresh, _cite(_READY_MARK.replace("×3", "×7"), _LIVE_MARK.replace("×7", "×3")))
    assert check.review(old, pending())["matched_by"] == "address"


def test_same_clock_different_day_or_nonidentical_limits_cannot_confirm_a_count():
    mark = _cite(_READY_MARK)
    older = _LINE.replace("02-03T", "02-02T")
    assert not check.review(events(_LINE, older), mark)
    assert not check.review(events(_LIVE, older), _cite(_LIVE_MARK, _READY_MARK))
    assert not check.review(events(_LINE.replace("04:06Z", "04:07Z"), _LINE.removesuffix("3") + "2"), mark)
    note = check.review(events(_LINE, _LINE), mark)
    assert note["event_rows"] == 2 and len(note["observations"]) == 1
    assert check.review(events(), _cite("Readiness 失败x3(至 03:04:06)"))["matched_by"] == "count_clock"


@pytest.mark.parametrize(
    "selector",
    [
        {"field": "involvedObject.kind=Deployment"},
        {"field": "involvedObject.name=different"},
        {"field": "involvedObject.uid=12345678-1234-1234-1234-123456789012"},
        {"label": "app=other"},
    ],
)
def test_matching_echo_does_not_authorize_a_filtered_event_scope(selector):
    assert not check.review(events(**selector), pending())
    a = events(field="involvedObject.uid=11111111-1111-1111-1111-111111111111")
    b = events(field="involvedObject.uid=22222222-2222-2222-2222-222222222222", cid="second")
    assert not check.review([*a, *b], pending())
