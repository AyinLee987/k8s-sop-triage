"""Check local evidence notes without assuming when a write began or ended."""

import pytest
from cart_write_scope_controls import cases
from test_cart_scope import note

from triage.cart_scope import timing_claim


@pytest.mark.parametrize(("bucket", "texts"), list(cases()))
def test_explicit_claims_keep_the_note_while_nearby_numbers_do_not(bucket, texts):
    positive = bucket in {"direct", "group", "transition", "allocated", "other_positive"}
    for text in texts:
        assert bool(timing_claim(text)) == positive, text
        assert bool(note(reason=text)) == positive, text


def test_no_duplicate_phrasings_in_contrast_set():
    phrases = [s for _, texts in cases() for s in texts]
    assert len(phrases) == len(set(phrases)) == 350


@pytest.mark.parametrize(
    "text",
    [
        "GetCart 比 AddItem 慢 300ms",
        "GET /cart 比加购慢 250 毫秒",
        "读取相比于 AddItem 慢 310ms",
        "相较于 AddItem 慢了 300ms",
        "比起加购耗时300ms",
        "加购比 GET /cart 慢 300ms",
        "若 AddItem 慢 300ms，会失败",
        "假定AddItem慢300ms",
        "已撤销 AddItem 用时 300ms",
        "日志说 AddItem 多出 300ms，但这只是推断",
        "AddItem慢300ms；实际只测到了GetCart",
        "AddItem耗时300ms 或 400ms",
        "预计 AddItem 耗时 300ms",
        "加购慢了 300ms，需验证",
        "每次调用（GetCart、除AddItem）慢300ms",
        "每次调用（GetCart、EmptyCart、AddItem除外）慢300ms",
        "每次调用（GetCart、含 AddItem)慢 300ms",
        "每次调用（GetCart、含 AddItem，另有扣款）慢 300ms",
        "AddItem耗时200ms；加购耗时300ms",
        "AddItem耗时200ms。加购耗时未知",
        "AddItem耗时200ms；这一点不成立",
        "X_AddItem 慢了 300ms",
        "AddItem3 慢了 300ms",
        "AddItem 慢了 300milliseconds",
        "AddItem 耗时 300ms" + " " * 4096,
        None,
        23,
        ["加购耗时 300ms"],
    ],
)
def test_do_not_transfer_the_delay_to_a_comparison_target_or_a_hypothesis(text):
    assert timing_claim(text) is None


@pytest.mark.parametrize(
    "text,kind",
    [
        ("加购多出约300ms", "direct"),
        ("每次调用（含 AddItem）稳定多出约 200–330ms", "group"),
        ("每个 RPC 调用(GetCart/EmptyCart,含 AddItem 操作)稳定多出约 280–340ms", "group"),
        ("AddItem 从 10ms 变为 300ms", "change"),
        ("多出的 300ms 都花在加购", "allocation"),
    ],
)
def test_claim_shape_is_a_fixed_category(text, kind):
    assert timing_claim(text) == kind
