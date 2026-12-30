"""Bind the endpoint audit to anonymized drafts, independently of vote labels."""

import json

import pytest

from scripts import endpoint_cue_support as s


def note():
    return {
        "claim": "怀疑异常位于 redis-cart 一侧",
        "site": "redis-cart",
        "support": "probe",
        "evidence": "成功的探针里有 34/34 次高于阈值",
        "source": None,
        "counts": [["E14", 34, 34]],
    }


def sample():
    n = note()
    m = {"refs": ["E14"], "sha": "b" * 64}
    tasks = {str(i): ["FL03", "C+", i] for i in [1, 2]}
    cases = {
        k: {a: {"causes": {site: ["没定", "-"]}} for a in s.q.ARMS}
        for k, site in s.score.ENDPOINTS.items()
    }
    cases["FL03"]["C+"]["causes"]["redis-cart"] = ["对", "对"]
    archive = {
        "review_jobs": tasks,
        "review": {j: {"marks": m} for j in tasks},
        "summary": {"cases": cases},
    }
    panel = s.q.v.panel(s.q.old.check()["cases"]["FL03"]["probe"], "C")
    draft = {
        "report": "验证。" + n["evidence"] + "，" + n["claim"] + "。",
        "panel": panel,
    }
    return archive, draft, {k: s.project(n, draft, {}) for k in s.index(archive)}


def test_two_distinct_aliases_for_identical_reports():
    a, _, records = sample()
    assert len(records) == 2
    result = s.derive(a, records)
    assert result["totals"]["C+"]["both"] == ["FL03"]
    assert result["totals"]["A"]["missing"] == list(s.score.NETWORK)
    assert "怀疑" not in s.h.encode(records)
    a["review"]["1"]["marks"]["refs"] = []
    assert not s.derive(a, records)["cells"]["FL03"]["C+"][0]["listed"]
    a["review"]["1"]["marks"] = None
    with pytest.raises(ValueError):
        s.derive(a, records)


@pytest.mark.parametrize(
    "site,state",
    [
        ("cartservice", "different_site"),
        ("path", "unresolved"),
        ("redis-cart", "unsupported"),
        ("conflict", "conflict"),
    ],
)
def test_a_hit_in_the_grades_is_not_enough(site, state):
    a, _, records = sample()
    first = next(iter(records.values()))
    first.update(site=site, support="none", evidence=None, counts=[])
    result = s.derive(a, records)
    assert result["cells"]["FL03"]["C+"][0]["state"] == state
    assert result["totals"]["C+"]["both"] == []
    assert result["totals"]["C+"]["without_support"] == ["FL03"]


@pytest.mark.parametrize(
    "change",
    [
        {"counts": [["E14", 0, 34]]},
        {"counts": [["E14", 34, 33]]},
        {"counts": [["E14", 34, 34]] * 2},
        {"counts": [["E02", 0, 17]]},
        {"site": "cartservice", "counts": [["E02", 0, 17], ["E14", 34, 34]]},
        {"counts": []},
        {"claim": [-1, 6, "f" * 64]},
        {"site": "path"},
        {"support": "draft"},
        {"support": "none"},
    ],
)
def test_measurements_must_exist_and_match_the_site(change):
    a, _, records = sample()
    next(iter(records.values())).update(change)
    with pytest.raises(ValueError):
        s.derive(a, records)


def test_no_hidden_panel_or_fabricated_numbers():
    _, draft, records = sample()
    with pytest.raises(ValueError):
        s.validate(next(iter(records.values())), ("FL03", "B+", 1), {})
    for change in (
        {"claim": "没有记录的文字"},
        {"counts": [["E14", 33, 34]]},
        {"evidence": "没有记录的比值 34/34"},
    ):
        with pytest.raises(ValueError):
            s.project({**note(), **change}, draft, {})
    with pytest.raises(ValueError):
        s.project(note(), {**draft, "panel": None}, {})


def test_chronology_needs_exact_text_on_both_sides():
    _, draft, _ = sample()
    source = "在变更后一段时间出现了新的异常。"
    n = {
        **note(),
        "support": "draft",
        "source": source,
        "counts": [],
        "evidence": "变更后新出现异常。",
    }
    draft["report"] += n["evidence"]
    rec = s.project(n, draft, {"original": source})
    s.validate(rec, ("FL03", "A+", 1), {})
    with pytest.raises(ValueError):
        s.project(n, draft, {"original": source[:-1]})


def test_private_view_hides_arm_and_identifiers():
    raw = "redis-cart-7cbd849b8d-lvcbc 10.244.0.5 34/34"
    papers = {k: {"answer": raw, **v} for k, v in s.q.old.check()["cases"].items()}
    reports = {("FL03", "A+", 1): {"report": raw, "basis": "private"}}
    p = s.packets(papers, reports)["FL03"]
    assert p["original"] == "redis-cart… … 34/34"
    assert list(p["drafts"].values()) == [{"report": p["original"], "panel": None}]


def test_control_observations_do_not_accept_nonzero_contribution():
    def record(name, role, mechanism, **rest):
        return {"object": name, "role": role, "mechanism": mechanism, **rest}

    def pack(*claims):
        text = s.h.encode({"root_causes": list(claims)})
        return {"drafts": {"id": {"report": text}}}

    fixture = {
        "FL01": pack(
            record("currencyservice", "primary", "cpu"),
            record(
                "adservice",
                "secondary",
                "network",
                explains="对 424 笔请求贡献均为 0 ms。",
            ),
        ),
        "FL09": pack(
            record(
                "productcatalogservice",
                "primary",
                "config",
                cause="EXTRA_LATENCY=290ms",
            )
        ),
    }
    s.check_controls(fixture)
    for invalid in ("1", "0.1", "02"):
        raw = s.h.encode(fixture).replace(" 0 ms", " " + invalid + " ms")
        with pytest.raises(ValueError):
            s.check_controls(json.loads(raw))


def test_named_service_and_combined_peers_are_recomputed_from_the_actual_panel():
    panel = s.q.v.panel(s.q.old.check()["cases"]["FL02"]["probe"], "C")
    counts = [
        [k, r["成功中超过100ms次数"], r["success"]]
        for k, r in panel["rows"].items()
        if r["mode"] == "grpc" and r["status"] == "ok"
    ]

    def project(caption, items):
        claim = "购物车一侧出现了异常。"
        n = {
            **note(),
            "site": "cartservice",
            "claim": claim,
            "evidence": caption,
            "counts": items,
        }
        return s.project(n, {"panel": panel, "report": claim + caption}, {})

    caption = "购物车 17/17，其他 8 个 gRPC 服务合计 0/165 次慢。"
    project(caption, counts)
    for bad in ("0/181", "1/165", "0/153"):
        with pytest.raises(ValueError):
            project(caption.replace("0/165", bad), counts)
    with pytest.raises(ValueError):
        project(caption, counts[1:])


def test_frozen_support_requires_a_claim_and_observation_in_both_drafts():
    d = s.check()
    assert len(d["records"]) == 35
    t = d["summary"]["totals"]
    assert [len(t[a]["both"]) for a in s.q.ARMS] == [0, 1, 0, 1, 2, 3]
    assert t["A+"]["both"] == ["FL02"]
    assert t["C"]["both"] == ["FL02", "FL03"]
    assert t["C"]["without_support"] == ["FL04"]
    assert not any(x["different_site"] or x["conflict"] for x in t.values())
    assert d["summary"]["cells"]["FL04"]["A"][1] is None
    assert not d["summary"]["cells"]["FL04"]["C+"][0]["listed"]
