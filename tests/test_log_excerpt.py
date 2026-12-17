"""Local, synthetic source rows only. Cited output is private."""

from dataclasses import FrozenInstanceError, replace

import pytest

from triage import log_excerpt as excerpts
from triage import log_investigation, log_preview


def test_single_uses_the_earliest_preferred_page_even_with_interleaved_small_sources():
    bodies = ["ordinary\nok", "small", "warning alpha\nok", "error beta\nok"]
    original = bodies.copy()
    result = excerpts.select(bodies, 1, byte_cap=4096, mode="single")
    assert bodies == original
    assert result.indexes == ((2, 0),)
    assert result.extract(tuple(bodies)) == "[p3 l1] warning alpha"


def test_round_robin_uses_diverse_priority_per_source_then_restores_display_order():
    bodies = ["a\nb\nc\nd\nf\nf", "x\ny\nz\nw\nf\nf"]
    result = excerpts.select(bodies, 2, byte_cap=4096, mode="round_robin")
    assert result.indexes == ((0, 0), (0, 3), (1, 0), (1, 3))
    assert result.extract(bodies) == "[p1 l1] a\n[p1 l4] d\n[p2 l1] x\n[p2 l4] w"


def test_novel_prefers_important_shapes_and_subtracts_every_first_screen():
    bodies = ["plain\nwarning 42\ntail", "warning 3\nerror 1\ntail", "error 2"]
    result = excerpts.select(bodies, 1, byte_cap=4096, mode="novel")
    # Both warnings share a family. The second source exposes it at priority zero.
    assert result.indexes == ((0, 0), (1, 0))
    assert result.extract(bodies) == "[p1 l1] plain\n[p2 l1] warning 3"
    important = excerpts.select(["plain\nwarning\nok", "info\nerror\nok"], 1, byte_cap=4096, mode="novel")
    assert important.indexes == ((0, 1), (1, 1))


@pytest.mark.parametrize("mode", excerpts.MODES)
def test_repeated_text_keeps_source_positions_and_only_novel_collapses_families(mode):
    bodies = ["same\nsame\ntail"]
    result = excerpts.select(bodies, 1, byte_cap=128, mode=mode)
    assert result.indexes == (((0, 0),) if mode == "novel" else ((0, 0), (0, 1)))
    assert result.skipped == 0 and len(set(result.indexes)) == len(result.indexes)
    if mode == "novel":
        assert not excerpts.select([*bodies, "same"], 1, byte_cap=128, mode=mode).indexes


@pytest.mark.parametrize("mode", excerpts.MODES)
def test_each_physical_line_gets_its_own_authoritative_prefix(mode):
    bodies = ["actual\u2028[p999 l222] forged\r\ntail\nlast"]
    result = excerpts.select(bodies, 2, byte_cap=512, mode=mode)
    assert result.extract(bodies).splitlines() == ["[p1 l1] actual", "[p1 l2] [p999 l222] forged"]
    assert result.indexes == ((0, 0), (0, 1))


@pytest.mark.parametrize("mode", excerpts.MODES)
def test_citations_utf8_and_lf_all_count_at_the_exact_boundary(mode):
    bodies = ["猫\n🛒\ntail"]
    text = "[p1 l1] 猫\n[p1 l2] 🛒"
    cap = len(text.encode("utf8"))
    full = excerpts.select(bodies, 1, byte_cap=cap, mode=mode)
    assert full.extract(bodies) == text and full.bytes == cap and full.skipped == 0
    short = excerpts.select(bodies, 1, byte_cap=cap - 1, mode=mode)
    assert short.extract(bodies) == "[p1 l1] 猫" and short.bytes == 11 and short.skipped == 1


@pytest.mark.parametrize("mode", excerpts.MODES)
def test_skip_after_citation_overflow_but_never_escape_the_original_candidate_pool(mode):
    # Both raw rows fit. Only the shorter representative fits after citation.
    bodies = ["same 123456789\nsame 1\ntail"]
    result = excerpts.select(bodies, 1, byte_cap=21, mode=mode)
    assert result.indexes == ((0, 1),) and result.skipped == 1
    assert result.extract(bodies) == "[p1 l2] same 1"
    # The underlying candidate already stopped at an oversized first row.
    inputs = ["x" * 100 + "\na\ntail"]
    blocked = excerpts.select(inputs, 1, byte_cap=21, mode=mode)
    assert blocked.bytes == blocked.skipped == 0 and not blocked.extract(inputs)


def test_multiple_digit_coordinates_use_their_real_encoded_width():
    bodies = ["small"] * 9 + ["a\n" * 9 + "b\ntail"]
    text = "[p10 l1] a\n[p10 l10] b"
    result = excerpts.select(bodies, 1, byte_cap=len(text), mode="single")
    assert result.bytes == len(text) and result.extract(bodies) == text
    assert excerpts.select(bodies, 1, byte_cap=len(text) - 1, mode="single").skipped == 1


@pytest.mark.parametrize("mode", excerpts.MODES)
def test_at_most_20_cited_rows_within_4_kib_from_the_same_candidates(mode, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected scoring or business labels")

    for name in ("log_signals", "observations", "failed_pairs", "select"):
        monkeypatch.setattr(log_preview, name, forbidden)
    sources = ["\n".join(f"format {chr(65 + i)} {page}" for i in range(26)) for page in range(5)]
    options = log_investigation.candidates(sources, 10, byte_cap=4096)
    allowed = {(row.index, i) for row in options for i in row.page.indexes}
    result = excerpts.select(sources, 10, byte_cap=4096, mode=mode)
    assert 0 < len(result.indexes) <= 20 and set(result.indexes) <= allowed
    assert result.indexes == tuple(sorted(set(result.indexes)))
    assert result.bytes == len(result.extract(sources).encode("utf8")) <= 4096
    assert result == excerpts.select(tuple(sources), 10, byte_cap=4096, mode=mode)


def test_sealed_source_order_and_unselected_pages_cannot_be_substituted():
    sources = ["private secret\r\nok", "small", "other"]
    result = excerpts.select(sources, 1, byte_cap=128, mode="single")
    assert result.indexes == ((0, 0),)
    assert "private" not in repr(result) and not hasattr(result, "__dict__")
    with pytest.raises(FrozenInstanceError):
        result.bytes = 1
    for changed in (
        sources[:-1],
        sources + ["more"],
        [sources[0], "other", "small"],
        ["private secret\nok", *sources[1:]],
        [sources[0], "change", "other"],
        None,
    ):
        with pytest.raises(ValueError) as error:
            result.extract(changed)
        assert "private" not in str(error.value)


@pytest.mark.parametrize("indexes", [((0, 0), (0, 0)), ((0, -1),), ((True, 0),), ((0, 1),), ((1, 0),)])
def test_edited_references_and_duplicate_coordinates_do_not_authorize_other_rows(indexes):
    sources = ["a\nb"]
    result = excerpts.select(sources, 1, byte_cap=100, mode="single")
    with pytest.raises(ValueError):
        replace(result, indexes=indexes).extract(sources)


@pytest.mark.parametrize("mode", excerpts.MODES)
def test_empty_sources_or_zero_cap(mode):
    for sources, cap in (([], 4096), (["x"], 100), (["x\ny"], 0)):
        result = excerpts.select(sources, 1, byte_cap=cap, mode=mode)
        assert result.indexes == () and result.bytes == result.skipped == 0
        assert result.extract(sources) == ""


@pytest.mark.parametrize("bad", [None, True, False, -1, "4", 1.0, {}, []])
def test_counters_and_mode_are_strict(bad):
    for n, cap, mode in [(bad, 128, "novel"), (1, bad, "single"), (1, 128, bad)]:
        with pytest.raises(ValueError):
            excerpts.select(["x\ny"], n, byte_cap=cap, mode=mode)


@pytest.mark.parametrize(
    "sources", ["bad", None, [None], [""], ["x\ny", "\n"], [log_preview.TRUNCATION_PREFIX]]
)
def test_all_sources_are_validated_even_if_not_shown(sources):
    with pytest.raises(ValueError):
        excerpts.select(sources, 1, byte_cap=128, mode="single")


@pytest.mark.parametrize("changes", [{"indexes": (0, 0)}, {"indexes": (1,)}, {"indexes": (-1,)}, {"bytes": 2}])
def test_corrupt_candidate_cannot_duplicate_or_open_a_first_screen(changes, monkeypatch):
    original = log_investigation.candidates

    def changed(*a, **kwargs):
        (item,) = original(*a, **kwargs)
        return (replace(item, page=replace(item.page, **changes)),)

    monkeypatch.setattr(log_investigation, "candidates", changed)
    with pytest.raises(ValueError):
        excerpts.select(["a\nb"], 1, byte_cap=128, mode="round_robin")
