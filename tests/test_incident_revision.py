"""A second reader can choose only the proposed split, never edit any other field."""

import json
from copy import deepcopy

import pytest
from test_decision_qualification import _pending
from test_decision_scope import _scenario

from triage import incident_revision as job


def _fixture():
    history, report = _scenario(True)
    report["root_causes"][0]["cause"] = "首页查询耗时变长"
    report["root_causes"][1]["mechanism"] = "app"
    report.update(
        not_causes=[{"object": "shippingservice", "why": "未改变"}],
        unexplained=["仍需另一份采样"],
        explanation="首页查询出现等待。",
    )
    return history, report


def _options(history):
    return {"prompt": history[0]["content"], "compacted": False}


def _split(packet):
    return {"choice": "separate", "binding": packet["binding"]}


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("fence", [True, False])
@pytest.mark.parametrize("qualifier", [True, False])
def test_only_one_classification_and_scoped_explanation(reverse, fence, qualifier):
    h, r = _fixture()
    if qualifier:
        r["explanation"] += "另有一笔因卡种被拒返回 500（与延迟无关）。"
    original = deepcopy(r["root_causes"][0])
    second = deepcopy(r["root_causes"][1])
    if reverse:
        r["root_causes"].reverse()
    msg = {**_pending(r, fence), "reasoning_content": "secret-reasoning"}
    before = deepcopy((h, msg))
    opts = _options(h)
    packet = job.prepare(h, msg, **opts)
    assert packet["secondary"] == second
    assert packet["frontend"]["request_ms"] == 12
    assert packet["frontend"]["source"]["completion_lines"] == [2]
    private = job.encode(packet)
    assert len(private) <= 12 * 1024
    for key in (b"private-req", b"secret-reasoning", b"tool_call_id", b"rpc error"):
        assert key not in private
    proposal = job.preview(h, msg, _split(packet), **opts)
    assert proposal.summary == {
        "version": 1,
        "state": "review_only",
        "turn": 2,
        "secondary_index": 0 if reverse else 1,
        "preserved_primary": 1,
        "has_preamble": False,
    }
    assert proposal.separated == second
    assert proposal.report == {
        **r,
        "root_causes": [original],
        "explanation": packet["if_separate"],
    }
    text = proposal.report["explanation"]
    assert text.startswith("首页查询出现等待。") and "12 毫秒" in text
    assert "与延迟无关" not in text and "拒收" in text and "500" in text
    assert "是否为同一笔" in text and "独立证据" in text
    assert not hasattr(proposal, "message")
    assert "paymentservice" not in repr(proposal)
    assert not job.prepare(h, _pending(proposal.report, fence), **opts)
    proposal.report["root_causes"].clear()
    proposal.separated.clear()
    packet["primary"].clear()
    packet["secondary"].clear()
    assert (h, msg) == before
    assert job.preview(h, msg, _split(packet), **opts).separated == second


@pytest.mark.parametrize(
    "change",
    [
        "uncertain",
        "keep",
        "extra",
        "stale",
        "compacted",
        "malformed_flag",
        "other_prompt",
        "new_draft",
        "changed_evidence",
        "protected",
        "partial",
    ],
)
def test_never_accept_unbound_or_free_form_mutations(change):
    h, r = _fixture()
    msg = _pending(r, True)
    opts = _options(h)
    decision = _split(job.prepare(h, msg, **opts))
    if change in ("keep", "uncertain"):
        decision["choice"] = change
    elif change == "extra":
        decision["report"] = {}
    elif change == "stale":
        decision["binding"] = "0" * 64
    elif change in ("compacted", "malformed_flag"):
        opts["compacted"] = change == "compacted" or 0
    elif change == "other_prompt":
        opts["prompt"] += "新问题"
    elif change == "new_draft":
        r["unexplained"] = ["已确认"]
        msg = _pending(r, True)
    elif change == "changed_evidence":
        h[-1]["content"] += "\n"
    elif change == "protected":
        msg["provider_specific_fields"] = {"signature": "opaque"}
    else:
        h.pop()
    assert not job.preview(h, msg, decision, **opts)


@pytest.mark.parametrize(
    "claim",
    [
        "第二项根因拖慢下单。",
        "拒卡导致下单延迟",
        "请看 root_causes[1]",
        "拒\n卡",
        "参照２",
        "这是 secondary 的结果",
        "与支付服务共享线程",
        "Retrying connections",
        "有排队",
        "同时挤占连接池",
    ],
)
def test_do_not_orphan_a_retained_primary_even_on_nested_links(claim):
    h, r = _fixture()
    r["root_causes"][0]["evidence"] = ["其他证据", claim]
    assert job.prepare(h, _pending(r, True), **_options(h)) is None


@pytest.mark.parametrize(
    "fault",
    [
        "real_payment",
        "also_payment",
        "two_secondary",
        "other_mechanism",
        "shared_pool",
        "retry",
        "unknown",
        "no_primary",
        "conflict",
        "many",
        "tool",
        "time",
        "stale",
        "bad_field",
        "future",
        "large",
        "contradiction",
    ],
)
def test_decline_ambiguous_or_unbounded_candidates(fault):
    h, r = _fixture()
    primary, secondary = r["root_causes"]
    if fault == "real_payment":
        primary["object"] = "paymentservice"
    elif fault == "also_payment":
        r["not_causes"].append({"object": "paymentservice"})
    elif fault == "two_secondary":
        r["root_causes"].append({"object": "shippingservice", "role": "secondary"})
    elif fault == "other_mechanism":
        secondary["mechanism"] = "network"
    elif fault == "shared_pool":
        secondary["evidence"] = ["额外占用连接池"]
    elif fault == "retry":
        secondary["cause"] += "，触发重试"
    elif fault == "unknown":
        secondary["alternatives"] = [{"mechanism": "app"}]
    elif fault == "no_primary":
        r["root_causes"].pop(0)
    elif fault == "conflict":
        r["explanation"] += "另有拒卡 500，cartservice 与延迟无关。"
    elif fault == "many":
        r["explanation"] += "与延迟无关。拒卡 500 与延迟无关。"
    elif fault == "tool":
        h[-1]["content"] = "no visible request"
    elif fault == "time":
        secondary["explains"] = "解释 1 个 HTTP 500；导致延迟增加 12 ms"
    elif fault == "stale":
        r["unexplained"] = ["待确认拒卡影响"]
    elif fault == "bad_field":
        secondary["evidence"] = [{"bad": "unexpected"}]
    elif fault == "future":
        r["actions"] = ["unauthorized"]
    elif fault == "large":
        primary["cause"] += "大" * 5000
    else:
        r["explanation"] = "另有卡种拒收 500，带来共享资源争用。"
    assert job.prepare(h, _pending(r, False), **_options(h)) is None


def test_preamble_veto_is_scoped_to_row_but_wraps_in_paragraphs():
    h, r = _fixture()
    p = _pending(r, True)
    table = (
        "| 服务 | 现象 |\n|---|---|\n| paymentservice | 拒卡 |\n| 日志服务 | 重试 |\n"
    )
    p["content"] = table + p["content"]
    packet = job.prepare(h, p, **_options(h))
    assert job.preview(h, p, _split(packet), **_options(h)).summary["has_preamble"]
    assert "日志服务" not in json.dumps(packet, ensure_ascii=False)
    p["content"] = "支付发生拒卡，\n该请求可能带来重试。\n\n" + p["content"]
    assert job.prepare(h, p, **_options(h)) is None


@pytest.mark.parametrize(
    "field, wording",
    [
        ("evidence", "见次要根因的下单 500 日志。"),
        ("evidence", "关键证据见 paymentservice 根因条目。"),
        ("explanation", "另有拒卡 500，首页查询与延迟无关。"),
        ("explanation", "日志中的拒卡 500 就是监控中的那笔失败。"),
        ("explanation", "本次有两个根因，首页查询缓慢和拒卡 500。"),
        ("explanation", "本次有两个根因，另有拒卡 500（与延迟无关）。"),
        ("explanation", "监控正好匹配一笔拒卡 500（与延迟无关）。"),
        ("explanation", "拒卡造成整体变慢。另有一笔拒卡 500（与延迟无关）。"),
    ],
)
def test_keep_links_and_disputed_explanations(field, wording):
    h, r = _fixture()
    if field == "evidence":
        r["root_causes"][0]["evidence"] = [wording]
    else:
        r["explanation"] += wording
    assert not job.prepare(h, _pending(r, False), **_options(h))


def test_audit_recomputes_choices_before_loading_marks(tmp_path, monkeypatch, capsys):
    from scripts import incident_revision_audit as audit

    def early():
        pytest.fail("early grade lookup")

    source = tmp_path / "private.json"
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    with monkeypatch.context() as m:
        m.setattr(audit.archived, "_history", early)
        frozen = audit._freeze()
        m.setattr(audit, "_freeze", lambda: frozen)
        audit.main(["--out", str(source)])
        stats = json.loads(capsys.readouterr().out)
        assert stats["screened"] == 24 and stats["selected"] == 1
        assert stats["prior_review_count"] == 3
        packet = json.loads(source.read_bytes())
        assert stats["payload_bytes"] == len(job.encode(packet)) == 3529
        assert stats["same_record_bytes"] == 195522
        assert stats["prior_review_bytes"] == 810604
        assert packet["frontend"]["request_ms"] == 298
        assert packet["frontend"]["source"]["issued"] == 13
        assert packet["frontend"]["source"]["returned"] == 14
        assert packet["frontend"]["source"]["completion_lines"] == [36]
        assert "与延迟无关" not in packet["if_separate"]
        assert "298 毫秒" in packet["if_separate"]
        f = source.read_bytes()
        with pytest.raises(SystemExit):
            audit.main(["--out", str(source)])
        assert source.read_bytes() == f
        a.write_bytes(job.encode(_split(packet)))
        b.write_bytes(job.encode({"choice": "keep", "binding": "0" * 64}))
        for decisions in ([a, a], [a, b], []):
            with pytest.raises(ValueError):
                audit.run(None, decisions)

    monkeypatch.setattr(audit, "_freeze", lambda: frozen)
    b.write_bytes(job.encode({**_split(packet), "choice": "uncertain"}))
    audit.main(["--decision", str(a), "--decision", str(b)])
    output = capsys.readouterr().out
    assert all(
        t not in output for t in ("FL09", "paymentservice", "request_id", str(a))
    )
    stats = json.loads(output)
    assert stats["history"]["passed_selected"] == 0
    assert stats["history"]["passed"] == 16
    assert stats["readers"][0] == {
        "choice": "separate",
        "preview": True,
        "preserved_other_fields": True,
        "retained_roots": 1,
    }
    assert stats["readers"][1] == {"choice": "uncertain", "preview": False}
