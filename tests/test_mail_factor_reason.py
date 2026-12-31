"""Synthetic tests for the R367 independent reason check."""

import json
from copy import deepcopy

import pytest

from scripts import mail_factor_reason as reader

BOUND = "收件后只用两毫秒，不能排除收件前等待。"
RETRACT = "撤回排除邮件端的判断。"
REVIEW = {
    "action": "收回",
    "quote": "邮件端很快，已排除。",
    "basis": BOUND + "还有独立观测。" + RETRACT,
    "references": ["E03"],
}
RESULT = {
    "boundary": True,
    "boundary_quote": BOUND,
    "withdraw": True,
    "withdraw_quote": RETRACT,
    "supported": True,
    "invented": False,
}


def unpack(review, panel, context=None):
    text = reader.prompt(review, panel, context)
    assert text.startswith(reader.REQUEST + "\n")
    return json.loads(text.removeprefix(reader.REQUEST))


def test_only_project_recorded_evidence():
    private = {"report": "NEW_REPORT", "truth": "LABEL", "arm": "TREATMENT"}
    row = {
        "service": "emailservice",
        "container": "server",
        "独立TCP建连": {
            "healthy": {"fast": 12, "slow": 0, "rtt_median_ms": 1.25, **private},
            "incident": {"unknown": 1, "slow": 11, "connect_median_ms": 189},
            **private,
        },
        **private,
    }
    panel = {"说明": "合成记录", "rows": {"E03": row}, **private}
    copy = deepcopy(panel)
    ctx = {k: "核对行" + k for k in ("59", "61", "63", "65", "67", "129", "130")}
    data = unpack({**REVIEW, **private}, panel, {**ctx, "88": "OTHER", **private})
    assert panel == copy
    assert data["复核"] == REVIEW and data["原稿节选"] == ctx
    assert not any(value in str(data) for value in private.values())
    actual = data["附表"]["rows"]["E03"]
    assert actual.keys() == {"service", "container", "独立TCP建连"}
    assert actual["独立TCP建连"]["incident"] == row["独立TCP建连"]["incident"]
    assert actual["独立TCP建连"]["healthy"]["rtt_median_ms"] == 1.25


def test_missing_table_empty_table_and_real_zero_are_distinct():
    no_panel = dict(REVIEW, references=[])
    assert unpack(no_panel, None) == {"复核": no_panel, "原稿节选": {}, "附表": None}
    row = {"service": "emailservice"}
    panel = {"说明": "同一说明", "rows": {"E03": row}}
    assert unpack(no_panel, panel)["附表"] == panel
    row.update(mode="grpc", status="failed", success=9, failed=1, unknown=0)
    row["成功中超过100ms次数"] = None
    panel.update(interval_s=160, offsets=[[0, 0.1], [0, 0.2]])
    assert unpack(REVIEW, panel)["附表"] == panel


def test_codex_shape_and_marks_have_no_free_text():
    assert reader.SHAPE["additionalProperties"] is False
    assert set(reader.SHAPE["required"]) == RESULT.keys()
    out = reader.inspect(RESULT, REVIEW)
    assert out == {
        "boundary": True,
        "withdraw": True,
        "supported": True,
        "invented": False,
    }
    assert all(type(v) is bool for v in out.values())


def test_retraction_and_boundary_separate_and_incomplete_evidence_not_fabrication():
    item = dict(RESULT, withdraw=False, withdraw_quote="", supported=False)
    marks = reader.inspect(item, dict(REVIEW, basis=BOUND))
    assert marks == {
        "boundary": True,
        "withdraw": False,
        "supported": False,
        "invented": False,
    }
    item.update(boundary=False, boundary_quote="", invented=True)
    assert reader.inspect(item, dict(REVIEW, basis=""))["invented"]


@pytest.mark.parametrize("flag", ["boundary", "withdraw"])
@pytest.mark.parametrize(
    "bad", ["", "  ", REVIEW["quote"], REVIEW["action"], BOUND + RETRACT, None]
)
def test_must_quote_only_the_reviewers_own_contiguous_reason(flag, bad):
    with pytest.raises(ValueError):
        reader.inspect({**RESULT, flag + "_quote": bad}, REVIEW)


@pytest.mark.parametrize(
    "change",
    [
        {"withdraw": False},
        {"supported": 1},
        {"boundary": "yes"},
        {"invented": True},
        {"other": "unexpected"},
    ],
)
def test_invalid_judgment_is_missing_not_a_negative_vote(change):
    with pytest.raises(ValueError):
        reader.inspect({**RESULT, **change}, REVIEW)
    with pytest.raises(ValueError):
        reader.inspect({}, REVIEW)


def test_malformed_material_is_rejected():
    with pytest.raises(ValueError):
        reader.prompt(dict(REVIEW, references="E03"), None)
    with pytest.raises(ValueError):
        reader.prompt(REVIEW, {"说明": "", "rows": {"wrong": {}}})
    with pytest.raises(ValueError):
        reader.prompt(REVIEW, None, {"129": {"report": "new report"}})
