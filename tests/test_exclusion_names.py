"""Synthetic exclusions only. No archived reports or answer keys."""

import json

import pytest

from scripts.exclusion_names import inspect


def answer(exclusions, roots=()):
    return json.dumps(
        {
            "root_causes": [{"object": r} for r in roots],
            "not_causes": [{"object": o, "why": why} for o, why in exclusions],
        },
        ensure_ascii=False,
    )


def test_original_groups_and_source_indices_survive_filtering():
    raw = answer(
        [
            ("购物车、catalog", "日志里未见 paymentservice 报错"),
            ("frontend、CARTSERVICE、frontend", "无新信息"),
            ("frontend、productcatalogservice", "无新信息"),
            ("CartService", "CPU 没有限流，Pod 就绪"),
        ],
        ["frontend (redis-cart)", "productcatalogservice", "Frontend"],
    )
    got = inspect(raw)
    assert got["status"] == "complete"
    assert got["roots"] == ["frontend", "productcatalogservice"]
    assert [r["index"] for r in got["rows"]] == [1, 2, 3, 4]
    a, b, c, d = got["rows"]
    assert a["A"] == a["B"] == a["C"] == []
    assert b["A"] == ["frontend", "cartservice"]
    assert b["B"] == b["C"] == ["cartservice"]
    assert b["signals"] == []
    assert c["A"] == got["roots"]
    assert c["B"] == c["C"] == []
    assert d["C"] == ["cartservice"]
    assert d["signals"] == ["resource", "probe"]
    assert json.loads(json.dumps(got)) == got
    assert "paymentservice" not in str(got)


@pytest.mark.parametrize(
    ("why", "expected"),
    [
        ("健康检查就绪，存活探针失败两次，重启 0", ["probe"]),
        ("CPU 配额和内存均正常，没有限流", ["resource"]),
        ("日志没有报错或 ERROR", ["log"]),
        ("本次镜像更新换版后没有再滚动发布", ["change"]),
        ("readiness probes，无版本变化", ["probe", "change"]),
        (
            "CFS正常，日志无异常，重启0次，本轮未见变更",
            ["resource", "log", "probe", "change"],
        ),
        ("旧版之外的备注", []),
    ],
)
def test_signal_families_use_reason_only(why, expected):
    raw = answer(
        [("boutique/Pod/adservice-56c8f89c4-xxxxx（paymentservice 镜像 CPU）", why)]
    )
    (row,) = inspect(raw)["rows"]
    assert row["signals"] == expected
    assert row["A"] == row["B"] == ["adservice"]
    assert row["C"] == (["adservice"] if len(expected) >= 2 else [])


def fence(obj):
    return "\n" + chr(96) * 3 + "json\n" + obj + "\n" + chr(96) * 3 + "\n"


def test_final_block_only_no_prose_or_earlier_draft():
    raw = "paymentservice 被排除。" + fence(answer([("shippingservice", "logs")]))
    raw += fence(answer([("redis-cart", "CPU正常")]))
    assert inspect(raw) == inspect(answer([("redis-cart", "CPU正常")]))
    assert inspect(raw + "后记") == {"status": "nonfinal", "roots": [], "rows": []}


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("", "missing"),
        ("frontend 被排除", "unstructured"),
        (fence(answer([])) + fence("{"), "malformed"),
        ('{"root_causes":[],"error":"failed"}', "reported_error"),
        (
            '{"root_causes":[],"not_causes":[{"object":"frontend","why":42}]}',
            "malformed",
        ),
        ('{"not_causes":[]}', "malformed"),
        ('{"root_causes":[],"not_causes":[{"object":["frontend"]}]}', "malformed"),
    ],
)
def test_no_repair_or_partial_fallback(text, status):
    assert inspect(text) == {"status": status, "roots": [], "rows": []}
