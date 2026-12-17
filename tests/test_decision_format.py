"""Separate finality, root extraction, trajectory parsing, message eligibility and strict editing."""

import json
from copy import deepcopy

import pytest
from test_diagnosis_draft import SUFFIX, answer, broken, early, example

from triage import cart_claim, decision_format, diagnosis_draft, holmes_io, trajectory


def _review(text):
    pending = {"role": "assistant", "content": text, "reasoning_content": "private-history"}
    before = deepcopy(pending)
    note = decision_format.inspect(pending)
    assert pending == before and note is not None
    for marker in ("段落保留", "private", "外文引号", "frontend", "cartservice", "sha256", "DSML"):
        assert marker not in json.dumps(note, ensure_ascii=False)
    report, status = holmes_io.diagnosis_block(text)
    assert note["final"] == status
    assert note["readable"] == (trajectory.parse_report({"result": text}) is not None)
    if report is not None:
        assert note["scope_supported"] == (cart_claim._report(pending) is not None)
        assert note["v4_filter"] == diagnosis_draft._v4(report) == (not note["deviation_count"])
        assert (note["batch"] == "complete") == holmes_io.valid_batch_claims(report.get("root_causes"))
    else:
        assert note["v4_filter"] is None and note["batch"] == status
        assert not note["readable"] and not note["scope_supported"]
    return note


@pytest.mark.parametrize(
    "mode",
    [
        "bare",
        "single",
        "two",
        "unclosed",
        "after",
        "prose",
        "blank",
        "reported_error",
        "incomplete",
        "duplicate",
    ],
)
def test_envelope_is_independent_of_the_last_readable_json(mode):
    text = json.dumps(example(), ensure_ascii=False)
    value = {
        "bare": text,
        "single": answer(text),
        "two": answer(text) + "\n" + answer(text),
        "unclosed": answer(text)[:-1],
        "after": answer(text) + "\n撤回",
        "prose": "private 单独正文",
        "blank": " ",
        "reported_error": answer(json.dumps({**example(), "error": "private"})),
        "incomplete": answer(json.dumps({**example(), "finish_reason": "length"})),
        "duplicate": answer('{"root_causes":[],"root_causes":[]}'),
    }[mode]
    note = _review(value)
    if mode in ("bare", "single", "two"):
        assert note["framing"] == {"bare": "bare", "single": "fenced", "two": "multiple"}[mode]
        assert note["scope_supported"] == (mode != "two")
        assert note["v4_filter"] is True and note["readable"]
    else:
        assert (
            note["final"]
            == {
                "unclosed": "malformed",
                "after": "nonfinal",
                "prose": "unstructured",
                "blank": "missing",
                "reported_error": "reported_error",
                "incomplete": "incomplete_answer",
                "duplicate": "malformed",
            }[mode]
        )
    assert note["punctuation"] is None


@pytest.mark.parametrize(
    "key,value,reason",
    [
        ("mechanism", "private", "choice"),
        ("confidence", ["private"], "choice"),
        ("role", {}, "choice"),
        ("cause", None, "text"),
        ("object", " ", "text"),
        ("explains", [], "text"),
        ("alternatives", [{"mechanism": "network"}], "alternatives"),
        ("evidence", [False], "list"),
        ("evidence", "text", "list"),
    ],
)
def test_missing_claims_and_unsupported_edit_shapes_do_not_imply_failed_investigations(key, value, reason):
    data = example()
    data["root_causes"][0][key] = value
    note = _review(answer(json.dumps(data)))
    assert note["batch"] == ("invalid_claims" if key in ("object", "cause") else "complete")
    assert note["readable"] and note["scope_supported"]
    assert note["deviations"] == [{"field": f"root_causes.0.{key}", "reason": reason}]


@pytest.mark.parametrize(
    "mode",
    [
        "extra",
        "missing",
        "missing_role",
        "missing_claims",
        "not_list",
        "blank",
        "wrong_type",
        "exclusion",
        "mixed",
        "nested",
    ],
)
def test_paths_are_fixed_and_never_include_arbitrary_private_keys(mode):
    data = example()
    root = data["root_causes"][0]
    if mode == "extra":
        root["private-extra"] = "private"
    if mode == "missing":
        del data["explanation"]
    if mode == "missing_role":
        del root["role"]
    if mode == "missing_claims":
        del data["root_causes"]
    if mode == "not_list":
        data["root_causes"] = {}
    if mode == "blank":
        data["explanation"] = " "
    if mode == "wrong_type":
        data["unexplained"] = {}
    if mode == "exclusion":
        data["not_causes"] = [{}]
    if mode == "mixed":
        data["root_causes"] = [None]
    if mode == "nested":
        data["not_causes"][0]["private-key"] = "private"
    note = _review(answer(json.dumps(data)))
    assert note["deviation_count"] == 1 and note["v4_filter"] is False
    if mode == "extra":
        assert note["deviations"] == [{"field": "root_causes.0", "reason": "extra"}]
    if mode == "missing":
        assert note["deviations"] == [{"field": "explanation", "reason": "missing"}]
    if mode in ("exclusion", "wrong_type"):
        assert note["batch"] == "complete" and not note["readable"]


@pytest.mark.parametrize("factory", [broken, early])
@pytest.mark.parametrize("trailer", [False, True])
def test_punctuation_never_makes_a_failed_original_readable(factory, trailer):
    text = answer(factory()) + ("\n" + SUFFIX if trailer else "")
    note = _review(text)
    expected = diagnosis_draft.suggest(text)
    issue = note["punctuation"]
    assert note["final"] == "malformed" and not note["scope_supported"]
    assert issue["trailing_markers"] == trailer and issue["kind"] == expected["kind"]
    assert issue["locations"] == [{"line": c["line"], "column": c["column"]} for c in expected["changes"]]
    assert issue["ambiguous_pairs"] == expected["alternative_splits"]


@pytest.mark.parametrize(
    "fields",
    [
        {"role": "tool"},
        {"content": None},
        {"tool_calls": [{}]},
        {"token_count": 1},
        {"signature": "private"},
        {"provider_specific_fields": {"signature": "private"}},
        {"reasoning_content": {}},
        {"content": "\ud800"},
    ],
)
def test_message_protection_precedes_repairs(fields):
    pending = {"role": "assistant", "content": answer(broken()), **fields}
    assert decision_format.inspect(pending) is None


def test_limit_output_and_count_all_rows():
    data = example()
    data["root_causes"] = [{"private-name": True}] * 375
    note = _review(json.dumps(data))
    assert note["deviation_count"] == 375 * 9 and len(note["deviations"]) == 12


def test_empty_list_is_a_shape_only_and_does_not_assert_a_correct_diagnosis():
    note = _review(json.dumps({**example(), "root_causes": []}))
    assert note["batch"] == "complete" and note["v4_filter"] is True
