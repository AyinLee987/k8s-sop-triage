"""Synthetic RPC handoffs and audit ledgers. No archived notes or live sessions."""

from itertools import product

import pytest

from scripts import rpc_client_audit as audit
from scripts import rpc_client_screen as screen

KEY = ("example", "author")
FALSE = ("recommendation", "GetProduct")
SHARED = ("frontend", "GetProduct")
ONE_READER = ("checkout", "ListProducts")


def test_english_method_boundaries_and_chinese_surroundings():
    assert screen.methods("前端调用gEtCaRt、支付.Charge()及 /catalog/GetProduct。") == {
        "GetCart",
        "Charge",
        "GetProduct",
    }
    assert not screen.methods(
        "取详情 GetProducts TryCharge Charged ReConvert ListProduct"
    )
    assert screen.methods("、".join(screen.METHODS)) == set(screen.METHODS)


@pytest.mark.parametrize(
    "method,allowed",
    [
        ("GetProduct", {"frontend", "checkout"}),
        ("GetCart", {"frontend", "checkout"}),
        ("GetQuote", {"frontend", "checkout"}),
        ("Convert", {"frontend", "checkout"}),
        ("ListProducts", {"frontend", "recommendation"}),
        ("ListRecommendations", {"frontend"}),
        ("Charge", {"checkout"}),
    ],
)
def test_client_table_allows_shared_methods(method, allowed):
    assert {k for k in screen.SERVICES if not audit.conditional((k, method))} == allowed


@pytest.mark.parametrize("boundary", ["。", "；", "!", "\n", ". "])
def test_cooccurrence_is_only_a_candidate(boundary):
    text = "推荐服务并未调用 GetProduct"
    assert audit.candidates({KEY: text})[KEY] == [FALSE]
    assert not screen.baseline("推荐服务" + boundary + "查 GetProduct")
    assert screen.baseline("checkoutservice 与 FE 讨论 GetProduct") == {
        SHARED,
        ("checkout", "GetProduct"),
    }


def test_extraction_matches_verbatim_and_keeps_one_quote_per_edge():
    text = "前端直接调 GetProduct。结账也调 getproduct。"
    edge = {
        "client": "frontend",
        "method": "GetProduct",
        "quote": "前端直接调 GetProduct",
    }
    other = {**edge, "client": "checkout", "quote": "结账也调 getproduct"}
    edges = [
        edge,
        edge,
        other,
        {**edge, "quote": "前端直接调GetProduct"},
        {**other, "method": "GetCart"},
        {**other, "client": "missing"},
    ]
    assert screen.extract(text, {"edges": edges}) == (
        {SHARED: edge["quote"], ("checkout", "GetProduct"): other["quote"]},
        4,
    )
    for item in ([], {}, {"edges": "text"}, {"edges": [], "other": True}):
        with pytest.raises(ValueError):
            screen.extract(text, item)


def result(event, *edges):
    return {
        "hits": dict.fromkeys(edges, "引用"),
        "event": event,
        "tokens": 20,
        "cached": 3,
        "output": 5,
        "seconds": 1,
        "invalid": 0,
    }


def test_shuffled_schedule_and_disjoint_reader_receipts(monkeypatch, tmp_path):
    papers = {(str(i), "agent"): f"第{i}份稿" for i in range(8)}
    plan = screen.schedule(papers)
    assert plan == screen.schedule(dict(reversed(papers.items())))
    assert sorted(plan.values()) == sorted(product(papers, "ab"))
    assert list(plan.values()) != sorted(plan.values())

    def fake(folder, text, *, execute):
        key, reader = plan[folder.name]
        assert not execute and papers[key] == text
        return result(folder.name, *([SHARED, FALSE] if reader == "a" else [SHARED]))

    monkeypatch.setattr(screen, "read", fake)
    results = screen.run(tmp_path, papers)
    header, *rows = audit.screened(papers, results)
    assert len(rows) == len(papers)
    for row in rows:
        d = dict(zip(header, row, strict=True))
        for r in "ab":
            assert plan[d[f"{r}_event"]] == ((d["run"], d["author"]), r)
        assert d["joint"] == "frontend.GetProduct"
        assert d["review_negative"] == 0
        assert "引用" not in row


def test_negative_sample_excludes_missing_rule_only_and_single_reader_hits():
    eligible = {(f"mock{i}", "agent") for i in range(7)}
    papers = {k: "未写明" for k in eligible}
    missing, rule, reported = [(k, "agent") for k in ("missing", "rule", "reported")]
    papers.update({missing: "未写明", rule: "前端 GetCart", reported: "GetProduct"})
    results = {(k, r): result(k[0] + r) for k, r in product(papers, "ab")}
    results[missing, "a"] = None
    results[reported, "b"] = result("reader-only", FALSE)
    review = audit.negative(papers, results)
    assert len(set(review)) == 3 and set(review) <= eligible
    assert review == audit.negative(dict(reversed(papers.items())), results)
    header, *rows = audit.screened(papers, results)
    selected = {row[:2] for row in rows if row[-1]}
    assert selected == set(review)
    missing_row = next(row for row in rows if row[:2] == missing)
    assert missing_row[header.index("a_event")] == ""


def test_reject_duplicate_and_unaccounted_reader_slots():
    papers = {KEY: "说明"}
    results = {(KEY, r): result("same") for r in "ab"}
    with pytest.raises(ValueError, match="duplicate"):
        list(audit.screened(papers, results))
    del results[KEY, "a"]
    with pytest.raises(ValueError, match="cohort"):
        list(audit.screened(papers, results))


def rule_materials(tmp_path):
    papers = {(str(i), "agent"): f"第{i}项推荐服务发起 GetProduct。" for i in range(5)}
    audit.pack(tmp_path, papers)
    packet = audit.rule_packet(papers, "A")
    assert len(packet) == 2
    rows = [
        {
            "id": item["id"],
            "edge": "recommendation.GetProduct",
            "verdict": "assert",
            "dispatch": True,
            "quote": item["text"],
        }
        for item in reversed(packet)
    ]
    return papers, rows


def test_reversed_rules_join_by_blind_id_not_position(tmp_path):
    papers, rows = rule_materials(tmp_path)
    groups = audit.balanced(papers)
    assert sorted(k for g in groups.values() for k in g.values()) == sorted(papers)
    screen.h.put(tmp_path / "rules" / "A" / "findings.json", rows)
    reviewed = audit.read_rule(tmp_path, papers, "A")
    for ident, key in groups["A"].items():
        assert reviewed[key, FALSE]["id"] == ident
        assert reviewed[key, FALSE]["quote"] == papers[key]


@pytest.mark.parametrize(
    "fault",
    ["missing", "repeated", "edge", "quote", "method", "action", "dispatch", "changed"],
)
def test_reject_missing_extra_or_unbound_rules(tmp_path, fault):
    papers, rows = rule_materials(tmp_path)
    first = rows[0]
    if fault == "missing":
        rows.pop()
    elif fault == "repeated":
        rows.append(first)
    elif fault == "edge":
        first["edge"] = "frontend.GetProduct"
    elif fault == "quote":
        first["quote"] = rows[1]["quote"]
    elif fault == "method":
        first["quote"] = "推荐服务发起"
    elif fault == "action":
        first["verdict"] = "ambiguous"
    elif fault == "dispatch":
        first["dispatch"] = 1
    else:
        papers = {k: v + "改动" for k, v in papers.items()}
    screen.h.put(tmp_path / "rules" / "A" / "findings.json", rows)
    with pytest.raises(ValueError):
        audit.read_rule(tmp_path, papers, "A")


def test_disputes_use_union_and_only_consensus_is_joint():
    papers = {KEY: "推荐没有发起 GetProduct。结账。ListProducts。"}
    readers = {
        (KEY, "a"): result("first", ONE_READER, SHARED),
        (KEY, "b"): result("second", SHARED),
    }
    rules = {(KEY, FALSE): {"verdict": "absent", "dispatch": False}}
    decisions = {(KEY, FALSE): ("absent", False), (KEY, ONE_READER): ("assert", True)}
    head, *rows = audit.conclusions(papers, readers, rules, decisions)
    assert head == audit.FLAGS
    assert rows == [
        (*KEY, *ONE_READER, 0, 1, 0, "", "", "assert", 1),
        (*KEY, *FALSE, 1, 0, 0, "absent", 0, "absent", 0),
    ]
    for incomplete, final in [
        ({}, decisions),
        (rules, {}),
        (rules, {**decisions, (KEY, SHARED): ("assert", False)}),
    ]:
        with pytest.raises(ValueError, match="missing conflict"):
            list(audit.conclusions(papers, readers, incomplete, final))
    for invalid in [("absent", True), ("assert", 1), ("unknown", False)]:
        with pytest.raises(ValueError, match="invalid final"):
            list(
                audit.conclusions(
                    papers, readers, rules, {**decisions, (KEY, ONE_READER): invalid}
                )
            )


def test_normalization_is_separate_and_bound_to_event(monkeypatch, tmp_path):
    docs = {KEY: "frontend\r\nGetProduct"}
    expected = {
        "client": "frontend",
        "method": "GetProduct",
        "quote": "frontend\nGetProduct",
    }
    readings = {}
    for name, k in screen.schedule(docs).items():
        f = tmp_path / name
        f.mkdir()
        data = name.encode()
        (f / "events.jsonl").write_bytes(data)
        readings[k] = {
            "event": screen.hashlib.sha256(data).hexdigest(),
            "hits": {},
            "invalid": 1,
        }
    monkeypatch.setattr(
        screen.h, "decode", lambda *args: {"result": {"edges": [expected]}}
    )
    extra = audit.line_breaks(tmp_path, docs, readings)
    assert list(extra.values()) == [{SHARED}, {SHARED}]
    assert all(not r["hits"] for r in readings.values())
    (tmp_path / "01" / "events.jsonl").write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed event"):
        audit.line_breaks(tmp_path, docs, readings)
