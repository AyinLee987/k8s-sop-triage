"""Development examples and constructed negatives only. No archived replies."""

import pytest

from scripts.option_claim import detect

POOL = ["alpha", "beta", "gamma", "alpha-cache"]
REC = "recommendationservice"
CAT = "productcatalogservice"


@pytest.mark.parametrize(
    ("text", "name", "chosen"),
    [
        (
            "输出枚举缺少 recommendationservice，故填次选 productcatalogservice。",
            REC,
            CAT,
        ),
        (
            "实际首选为 productcatalogservice，证据支持直接派单，但回包格式缺少该选项，因此暂缓派单。",
            CAT,
            REC,
        ),
        (
            "首选派给 productcatalogservice，但回包格式缺少该选项，暂缓派给 recommendationservice。",
            CAT,
            REC,
        ),
        (
            "归因未定。⚠️ 输出选项中没有「alpha-cache」，故改填 beta。",
            "alpha-cache",
            "beta",
        ),
        ("首选服务是 alpha，但输出枚举不包含该服务。", "alpha", "beta"),
        ("核对如下；回包格式中未提供 alpha 这一项，改选 beta。", "alpha", "beta"),
        ("另有检查。\n首选 alpha，但该服务不在输出选项中。", "alpha", "beta"),
        ("JSON Schema 未列出 'alpha'，只能改用 beta。", "alpha", "beta"),
        ("alpha 不在可选服务列表中，改填 beta。", "alpha", "beta"),
        ("候选尚待复核。输出选项不含“alpha”，次选为 beta。", "alpha", "beta"),
        ("首选 alpha 不在输出选项里。", "alpha", "beta"),
    ],
)
def test_unambiguous_exact_offsets(text, name, chosen):
    pool = [*POOL, REC, CAT]
    result = detect(text, chosen, pool, pool[::-1])
    start = text.index(name)
    assert result == {
        "mention": True,
        "service": name,
        "start": start,
        "end": start + len(name),
    }
    assert text[result["start"] : result["end"]] == name


def blank(mention):
    return {"mention": mention, "service": None, "start": None, "end": None}


def test_parallel_target_is_a_mention_only():
    text = "原登记的 promo-feed-sync 受限周期占 87%，仍建议并行核查，但输出选项中没有该服务。"
    pool = ["promo-feed-sync", "alpha"]
    assert detect(text, "alpha", pool, pool) == blank(True)


@pytest.mark.parametrize(
    "text",
    [
        "输出枚举缺少 alpha。",
        "输出枚举缺少 alpha，但与本次选择无关。",
        "输出枚举缺少 alpha，仍然认为 beta 是首选。",
        "输出枚举缺少 alpha，故填次选 gamma。",
        "输出枚举缺少 alpha，故填次选 outside。",
        "首选 alpha，但输出枚举缺少该选项，故填次选 outside。",
        "alpha 不在可选服务列表中。",
        "首选 gamma，输出枚举缺少 alpha，故填次选 beta。",
        "输出枚举缺少 alpha 或 gamma，故填次选 beta。",
        "输出枚举缺少 alpha。故填次选 beta。",
        "输出枚举中没有该选项。",
        "输出枚举缺少 alpha 和 gamma。",
        "输出选项中没有 alpha，另外输出枚举也未列出 gamma。",
        "alpha 或 gamma 不在输出枚举里。",
        "输出选项缺少 alpha，改填 gamma。",
        "alpha 最慢。输出枚举缺少 alpha。",
        "首选 alpha，备选 gamma，但回包格式缺少该选项。",
        "首选 alpha，首选 gamma，但回包格式缺少该选项。",
        "首选 alpha。回包格式缺少该选项。",
        "如果输出枚举缺少 alpha，才会选择 beta。",
        "输出选项中没有 alpha？",
        "输出枚举可能缺少 alpha，回包格式缺少该选项。",
        "并列首选 alpha，但回包格式缺少该选项。",
        "输出枚举缺少 Alpha。",
        "输出枚举缺少 alpha-service。",
        "输出枚举缺少 alpha.prod。",
        "输出枚举缺少 alpha_1。",
        "输出枚举缺少 alpha:7777。",
        "输出枚举缺少 beta。",
        "输出枚举缺少未命名的服务。",
        "foo.alpha 不在输出选项里。",
    ],
)
def test_recognize_risk_without_autofilling(text):
    assert detect(text, "beta", POOL, POOL) == blank(True)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "trace 排行中缺少 alpha，不能断言不存在。",
        "输出枚举有 alpha，但没有该服务的追踪样本。",
        "首选 alpha，回包格式缺少 trace 样本。",
        "输出选项中没有指标样本。",
        "输出枚举并没有缺少 alpha。",
        "输出枚举没有缺少 alpha。",
        "并非输出枚举缺少 alpha。",
        "我不认为输出选项中没有 alpha。",
        "alpha 在允许的服务清单中。",
        "首选 alpha，输出选项未缺失。",
        "不在前 20 个追踪操作中的 alpha 仍可填报。",
        "首选 alpha，但给定的日志中缺少该服务。",
    ],
)
def test_no_output_absence_assertion(text):
    assert detect(text, "beta", POOL, POOL) == blank(False)


@pytest.mark.parametrize(
    ("candidates", "allowed", "chosen"),
    [
        (POOL, POOL[:-1], "beta"),
        (POOL[1:], POOL, "beta"),
        (POOL, POOL + ["alpha"], "beta"),
        (POOL + ["alpha"], POOL, "beta"),
        (POOL[1:], POOL[1:], "beta"),
        (POOL, POOL, "other"),
        ([], [], "beta"),
    ],
)
def test_true_absence_duplicates_and_mismatched_option_lists(
    candidates, allowed, chosen
):
    assert detect("输出枚举缺少 alpha。", chosen, candidates, allowed) == blank(True)
