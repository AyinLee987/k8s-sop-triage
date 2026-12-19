"""Public synthetic references. Matching an example is not evidence of membership."""

import json

import pytest
from test_drift_symptom_scope import _card, _history, _log
from test_visible_failures import CODE

from scripts import drift_request_references as lab

KEY = "private-a91cb213"


def _report(*batches, text=""):
    rows = _history(*batches)
    rows[-1] = {"role": "assistant", "content": json.dumps({"root_causes": [], "unexplained": [text]})}
    return rows


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(
    "text,full,prefix",
    [
        ("only an example " + KEY, 1, 0),
        ("日志" + KEY + "未必计入摘要", 1, 0),
        ("", 0, 0),
        ("x" + KEY, 0, 0),
        (KEY + "-2", 0, 0),
        (KEY[:-2], 0, 1),
        (KEY[:7], 0, 0),
    ],
)
def test_repeated_ids_only_count_once_and_examples_are_counted_too(strict, text, full, prefix):
    entry = _log(*_card(KEY))
    rows = _report([entry], [entry], text=text)
    result = lab.counts(rows, strict=strict)
    assert result["summary"] == result["parsed"] == 1
    assert result["checkout_500_ids"] == result["5xx_ids"] == result["complete_ids"] == 1
    # JSON escapes adjacent to a request ID can join its raw ASCII token.
    assert result["checkout_500_fields_ids"] == result["complete_either_runs"] == full
    assert result["complete_raw_runs"] == (full if text.isascii() else 0)
    assert result["checkout_500_prefix_ids"] == prefix
    assert "private" not in str(result)


@pytest.mark.parametrize("marker", [KEY, KEY[:9]])
def test_visible_reference_coordinates_never_certify_sample_identity(marker):
    h = _report([_log("blank", *_card(KEY))], text="无匹配证据\n不能认定 " + marker + " 在摘要内")
    h[-1]["reasoning_content"] = KEY
    [position] = lab._positions(h)
    assert position == {
        "answer_turn": 2,
        "field": "unexplained.0",
        "line": 2,
        "reference": "full" if marker == KEY else "unique_visible_prefix",
        "issued": 1,
        "visible_from": 2,
        "completion_line": 3,
    }
    h[-1]["content"] = json.dumps({"root_causes": [], KEY: KEY})
    assert not lab._positions(h)
    h[-1]["content"] = "invalid " + KEY
    assert lab._positions(h) is None


def test_prefix_ambiguity_escapes_and_conflicting_peers():
    entry = _log(*_card(KEY))
    h = _report([entry, _log(*_card(KEY + "2"))], text=KEY[:-1])
    assert lab.counts(h, strict=True)["complete_prefix_ids"] == 0
    h = _report([entry], text=KEY)
    h[-1]["content"] = h[-1]["content"].replace(KEY, r"\u0070" + KEY[1:])
    out = lab.counts(h, strict=True)
    assert out["complete_raw_ids"] == 0 and out["complete_fields_ids"] == 1
    other = {**_card(KEY)[1], CODE: 200}
    h = _report([entry], [_log(other)], text=KEY)
    assert lab.counts(h, strict=False)["complete_ids"] == 0
    h = _report([_log(*_card("another-key"))], text=KEY)
    assert lab.counts(h, strict=True)["complete_either_ids"] == 0
