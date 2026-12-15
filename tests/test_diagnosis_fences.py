"""Synthetic Markdown boundaries shared by diagnosis and punctuation review."""

import json
from hashlib import sha256

import pytest

from triage.diagnosis_draft import _CLOSERS, suggest
from triage.holmes_io import diagnosis_block, json_fence

F = chr(96) * 3
REPORT = {"root_causes": [], "not_causes": [], "unexplained": [], "explanation": "final"}
VALID = json.dumps(REPORT)
BROKEN = VALID.replace("final", '请将"内层"转义')


def fenced(body, tag="json"):
    return f"{F}{tag}\n{body}\n{F}"


@pytest.mark.parametrize(
    "outer",
    [F, F + "text", F + "json", F + "json5", F + "x" * 100, F + chr(96) + "json", "~~~", "~~~~json"],
)
def test_inner_example_never_becomes_a_decision_or_a_draft(outer):
    prefix = "上文\n  " + outer + "\n这是示例\n"
    assert diagnosis_block(prefix + fenced(VALID))[0] is None
    assert suggest(prefix + fenced(BROKEN)) is None


@pytest.mark.parametrize("marker", ["~~~", "~~~~~", chr(96) * 4, chr(96) * 12])
def test_a_longer_or_tilde_wrapper_shields_all_inner_fences_until_its_own_end(marker):
    opener = marker + "markdown\n"
    inside = opener + fenced(VALID) + "\n" + marker[:-1] + "\n" + fenced(VALID)
    assert diagnosis_block(inside)[0] is None
    closed = inside + "\n  " + marker + marker[0]
    assert diagnosis_block(closed) == (None, "unstructured")
    assert diagnosis_block(closed + "\n" + fenced(VALID)) == (REPORT, "complete")
    assert suggest(opener + fenced(BROKEN) + "\n" + marker) is None


@pytest.mark.parametrize("prefix", ['{"root_causes":[\n', "[\n", '[{"object":\n'])
def test_a_broken_outer_json_value_cannot_supply_a_nested_answer(prefix):
    assert diagnosis_block(prefix + fenced(VALID)) == (None, "malformed")
    assert suggest(prefix + fenced(BROKEN)) is None


@pytest.mark.parametrize("prior", [fenced('{"actions":[]}'), F + 'json{"actions":[]}' + F])
@pytest.mark.parametrize("gap", ['{"example":\n', '说明\n{"draft":1}\n{"example":\n', "[1,\n"])
def test_an_interrupted_object_after_a_closed_draft_cannot_expose_an_inner_plan(prior, gap):
    text = prior + "\n" + gap + fenced('{"actions":[{"op":"example"}]}')
    with pytest.raises(ValueError, match="unfinished outer"):
        json_fence(text, lowercase_only=True)
    assert diagnosis_block(text) == (None, "malformed")


def test_complete_intervening_values_allow_a_later_top_level_decision():
    gap = '\n说明\n{"draft": [\n  {"nested": true}\n]}\n[1,2]\n'
    assert diagnosis_block(fenced("{}") + gap + fenced(VALID)) == (REPORT, "complete")


@pytest.mark.parametrize("infix", [F, F + "json", "}" + F, "~~~json", chr(96) * 9])
def test_literal_fences_inside_a_string_are_not_delimiters(infix):
    report = {**REPORT, "explanation": "before " + infix + ' "after"'}
    body = json.dumps(report)
    for text in (body, fenced(body), F + "json" + body + F):
        assert diagnosis_block(text) == (report, "complete")


@pytest.mark.parametrize("opening", ["json ", "json", "JSON\n", "Json\r\n"])
@pytest.mark.parametrize("closing", ["", "\n", " \r\n  "])
def test_valid_compact_forms_and_original_offsets(opening, closing):
    text = f"说明 🧪\n  {F}{opening}{VALID}{closing}{F} \t"
    span = json_fence(text)
    assert text[span.body_start : span.body_end].strip() == VALID
    assert text[span.end :] == " \t"
    assert diagnosis_block(text) == (REPORT, "complete")


@pytest.mark.parametrize(
    "marker", [F + "JSON", F + "Json", F + " json", F + "json5", "~~~json", chr(96) * 4 + "json"]
)
def test_lowercase_only_never_accepts_other_labels_or_fence_lengths(marker):
    closing = marker[: len(marker) - len(marker.lstrip(marker[0]))]
    assert json_fence(marker + "\n" + VALID + "\n" + closing, lowercase_only=True) is None
    assert json_fence(fenced(VALID), lowercase_only=True) is not None


@pytest.mark.parametrize(
    "last",
    [
        fenced("{broken"),
        F + "json\n" + VALID,
        F + "json\n" + VALID + "\n~~\n",
        F + "json\n" + VALID + "\n" + F + chr(96),
        F + "json\n" + VALID + "\n" + F + "json\n{}\n" + F,
        F + "markdown\n" + fenced(VALID),
        "~~~text\n" + fenced(VALID),
        fenced(VALID) + "\nwithdrawn",
    ],
)
def test_do_not_fall_back_to_an_earlier_valid_draft(last):
    text = fenced('{"root_causes":["old"]}') + "\n" + last
    assert diagnosis_block(text)[0] is None
    assert suggest(text) is None


def test_multiple_independent_drafts_use_the_final_block_but_punctuation_review_requires_one():
    for earlier in (fenced("{}"), fenced("{malformed"), '{"root_causes":[]}'):
        assert diagnosis_block(earlier + "\n" + fenced(VALID)) == (REPORT, "complete")
    assert suggest(fenced("{}") + "\n" + fenced(BROKEN)) is None
    assert suggest(F + "json" + BROKEN + F) is None


@pytest.mark.parametrize("suffix", ["", "\n" + "\n".join(_CLOSERS), "\r\n".join(_CLOSERS)])
def test_punctuation_stays_within_the_multiline_body_even_with_literal_ticks(suffix):
    body = BROKEN.replace("请将", F + "json 请将")
    text = f"说明 🧪\r\n  {F}JSON\t\r\n{body}\r\n  {F}" + suffix
    note = suggest(text)
    assert note["trailing_markers"] == bool(suffix)
    assert text[note["body_start"] : note["body_end"]] == body
    assert len(note["changes"]) == 2
    for change in reversed(note["changes"]):
        offset = change["offset"]
        assert text[offset] == '"'
        text = text[:offset] + change["new"] + text[offset + 1 :]
    repaired = text[note["body_start"] : note["body_end"] + 2]
    assert sha256(repaired.encode()).hexdigest() == note["body_sha256"]
    assert json.loads(repaired)["explanation"] == F + 'json 请将"内层"转义'
    assert (diagnosis_block(text)[0] is None) == bool(suffix)


def test_large_number_of_markers_cannot_restart_an_open_json_block():
    assert diagnosis_block((F + "json\n") * 20_000 + VALID + "\n" + F) == (None, "malformed")


def test_non_decision_fence_cannot_hide_unclosed_json():
    prefix = '{"example":\n~~~text\nnote\n~~~\n'
    assert diagnosis_block(prefix + fenced(VALID)) == (None, "malformed")
