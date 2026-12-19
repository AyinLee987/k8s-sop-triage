"""Synthetic report locations only. Never promote a Pod prefix to a ReplicaSet observation."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_rows import _OLD, _ONE, _ROW, _TWO, _origin, _page
from test_table_columns import _table
from test_tool_localization_query import _raw

from scripts import drift_revision_mentions as mentions

_N = _ROW["r"]
_MATCH = f"{_ONE} revision: {_N}"
_OTHER = dict(_ROW, n=_TWO, r="9876543")
_POD = _ONE + "-abcde"
_LONG = f"{_POD} revision: {_N}"
_TICKS = chr(96) * 3


def _pods(*names, columns="N:.metadata.name", **kwargs):
    entry = _table("pods", columns, count=len(names), **kwargs)
    data = json.loads(entry["result"]["data"])
    data["rows"] = [n + "   placeholder" * columns.count(",") for n in names]
    entry["result"]["data"] = json.dumps(data)
    return entry


def _report(**extra):
    return json.dumps({"root_causes": []} | extra)


def _block(text):
    return f"{_TICKS}json\n{text}\n{_TICKS}"


def _read(text, *batches):
    raw = _raw(*(batches or ([_origin()], [_page([_ROW, _OTHER])])))
    raw["messages"][-1].update(content=text, reasoning_content=_MATCH)
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    item = mentions.audit(raw["messages"], raw["tool_calls"])
    assert raw == before
    assert all(x not in json.dumps(item) for x in (_ONE, _TWO, _N, _OTHER["r"], "private", "abcde"))
    return item


def _hits(line):
    return _read(_report(explanation=line))["pages"][0]["mentions"]


@pytest.mark.parametrize(
    "line", [_MATCH, f"对象{_ONE}，修订号为{_N}。", f"不认可 {_ONE} REVISION={_N}", f"{_ONE}（版本号：{_N}）"]
)
def test_exact_words_include_denials_without_claiming_reliance(line):
    assert _hits(line) == [{"field": "explanation", "line": 1, "kind": "same_digits"}]


def test_compare_using_the_same_object_on_the_same_page_only():
    assert _hits(f"{_TWO} revision {_N}")[0]["kind"] == "other_digits"
    item = _read(
        _report(explanation=_MATCH),
        [_page([_ROW])],
        [_origin(), _page([dict(_ROW, r=_OTHER["r"])])],
        [_page([_ROW])],
    )
    assert [(p["phase"], p["mentions"][0]["kind"]) for p in item["pages"]] == [
        ("earlier", "same_digits"),
        ("parallel", "other_digits"),
        ("later", "same_digits"),
    ]


def test_only_decoded_fields_and_real_line_numbers_not_serialized_json():
    report = _report(
        root_causes=[
            {
                "object": _ONE,
                "cause": "revision " + _N,
                "evidence": [_ONE, "revision " + _N, "prefix\n" + _MATCH],
            }
        ],
        not_causes=[{"object": _ONE, "why": "revision " + _N}],
        **{_MATCH: _MATCH},
    )
    item = _read(_block(report))
    assert item["readable_single"] and item["cue_in_fields"]
    assert item["pages"][0]["mentions"] == [
        {"field": "root_causes.0.evidence.2", "line": 2, "kind": "same_digits"}
    ]


def test_outside_text_and_trailing_text_never_grant_a_final_decision():
    text = "\n" + _MATCH + "\n" + _block(_report(explanation=_MATCH)) + "\n" + _MATCH
    item = _read(text.replace("\n", "\r\n"))
    assert item["final"] == "nonfinal" and not item["cue_in_fields"] and not item["readable_single"]
    assert item["pages"][0]["mentions"] == [
        {"field": "before", "line": 2, "kind": "same_digits"},
        {"field": "after", "line": 6, "kind": "same_digits"},
    ]


@pytest.mark.parametrize(
    "text",
    [
        _block(_report(explanation=_MATCH)) + "\n" + _block(_report()),
        _block(_report(explanation=_MATCH)) + "\n" + _TICKS + "json",
        _MATCH + "\n" + _block("{invalid"),
        _report(explanation=_MATCH) + "\n" + _block(_report()),
        _report(private=_MATCH),
        _report(),
    ],
)
def test_skip_invalid_unscoped_private_and_previous_drafts(text):
    item = _read(text)
    assert not item["cue_in_fields"] and not item["pages"][0]["mentions"]


@pytest.mark.parametrize(
    "line",
    [
        "x." + _MATCH,
        "x-" + _MATCH,
        _MATCH.replace(_ONE, _ONE + "x"),
        _MATCH.replace(_ONE, _ONE + "_1"),
        _MATCH.replace(" ", "\n"),
        "revision " + _N,
        _ONE,
    ],
)
def test_only_the_full_name_in_a_single_field_line(line):
    assert not _hits(line)


@pytest.mark.parametrize("line", [_MATCH + "4", _MATCH.replace(_N, "1" + _N)])
def test_matching_some_digits_is_not_numeric_agreement(line):
    assert _hits(line)[0]["kind"] == "other_digits"


@pytest.mark.parametrize(
    "line",
    [
        _MATCH + "ms",
        _MATCH + " 毫秒",
        _MATCH + "个副本",
        _MATCH + ".1",
        _MATCH + ":01",
        _MATCH + "-8",
        _MATCH + "e3",
        _MATCH + ", 9",
        _MATCH + "，9",
        _MATCH + "|9",
        _MATCH.replace(_N, "0" + _N),
        _MATCH.replace("revision", "prevision"),
        _MATCH + " " + _TWO,
        _MATCH + " revision 3",
        _ONE + " " + _MATCH,
    ],
)
def test_no_binding_for_multiple_names_numbers_or_unrecognised_syntax(line):
    assert _hits(line)[0]["kind"] == "ambiguous"


def test_name_in_other_pod_table_only_counts_as_a_longer_token():
    item = _read(_report(explanation=_LONG), [_pods(_POD)], [_origin()], [_page([_ROW])])
    page = item["pages"][0]
    assert page["pod_tables"] == [{"issued": 1, "owner_path": False}]
    assert page["mentions"] == [
        {"field": "explanation", "line": 1, "kind": "longer_name", "pod_tables": [1], "same_digits": True}
    ]


@pytest.mark.parametrize(
    "table",
    [_pods(_POD, _POD), _pods(_POD, namespace="another"), _pods(_POD, columns="N:.metadata.namespace")],
)
def test_duplicate_or_unscoped_pod_lists_do_not_support_even_a_name_check(table):
    item = _read(_report(explanation=_LONG), [_origin(), table], [_page([_ROW])])
    assert item["pages"][0]["mentions"][0]["pod_tables"] == []


@pytest.mark.parametrize(
    "path,projected",
    [
        (".metadata", True),
        (".metadata.ownerReferences", True),
        (".metadata.ownerReferences[0].name", True),
        (".metadata.ownerReferencesFake", False),
    ],
)
def test_even_requesting_ownership_is_not_a_validated_link(path, projected):
    pods = _pods(_POD, columns="N:.metadata.name,O:" + path)
    page = _read(_report(explanation=_LONG), [pods], [_origin()], [_page([_ROW])])["pages"][0]
    assert page["pod_tables"][0]["owner_path"] is projected
    assert page["mentions"][0]["kind"] == "longer_name"


def test_pod_table_requires_its_own_original_receipt():
    raw = _raw([_pods(_POD)], [_origin()], [_page([_ROW])])
    raw["messages"][-1]["content"] = _report(explanation=_LONG)
    raw["tool_calls"][0]["result"]["data"] = "{}"
    with pytest.raises(ValueError):
        mentions.audit(raw["messages"], raw["tool_calls"])


@pytest.mark.parametrize("row", [dict(_ROW, created=_OLD), dict(_ROW, r=None)])
def test_no_match_for_null_or_different_creation(row):
    assert not _read(_report(explanation=_MATCH), [_origin()], [_page([row])])["pages"]


@pytest.mark.parametrize("issue", ["missing", "wrong_archive"])
def test_missing_tools_or_a_mismatched_archive_cannot_be_negative_controls(issue):
    raw = _raw([_origin() if issue == "missing" else _pods(_POD)])
    if issue == "missing":
        raw["messages"] = [m for m in raw["messages"] if m["role"] != "tool"]
    else:
        raw["tool_calls"][0]["tool_call_id"] = "unrelated"
    with pytest.raises(ValueError) as exc:
        mentions.audit(raw["messages"], raw["tool_calls"])
    assert "SENSITIVE_TEST_SENTINEL" not in str(exc.value)


@pytest.mark.parametrize("name", ["7", "revision"])
def test_revision_phrase_cannot_supply_its_own_object_name(name):
    assert not list(mentions._mentions([("before", 1, "revision 7")], {name}, {name: "7"}, {}))


def test_escaped_json_cue_is_visible_in_decoded_report():
    item = _read(_report(explanation=f"{_ONE} 修订号 {_N}"))
    assert item["cue_in_fields"] and item["cue_anywhere"]


@pytest.mark.parametrize("line", [_MATCH + ".", "revision " + _N + ", " + _ONE + "."])
def test_sentence_period_at_end(line):
    assert _hits(line)[0]["kind"] == "same_digits"
