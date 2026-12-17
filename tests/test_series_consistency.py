"""An exact duplicated median must not survive in only one field of a preview."""

from copy import deepcopy
from itertools import product

import pytest
from test_reported_series import PRIVATE, record, root
from test_trajectory_draft import load, prepare_one

from triage import decision_series, reported_series, trajectory, wording


def _item(median):
    return root(
        cause="间隔 10–50 毫秒（" + median + "）",
        explains="实测中位 20 毫秒。",
        evidence="全部 5 单，上一处理→支付开始为 10、20、30、40、50 毫秒",
    )


def _local(raw):
    trace = trajectory.review(raw)
    view = reported_series.inspect(raw, trace)
    return view, wording.plan(raw, trace, view, None, None)


@pytest.mark.parametrize("measure,unit", tuple(product(("中位", "中位数为", "P50="), ("ms", "毫秒"))))
@pytest.mark.parametrize("approx", ["", "~", "约", "≈"])
def test_two_review_paths_agree_on_a_single_median(measure, unit, approx):
    raw = record(_item(measure + approx + "20" + unit))
    before = deepcopy(raw)
    view, draft = _local(raw)
    local = wording.preview(raw, draft)
    pending = decision_series.preview(raw["messages"][-1])
    assert view["items"][0]["median_ms"] == 30
    assert bool(local) == bool(pending) == bool(approx)
    if approx:
        [edit] = local["fields"]
        assert edit["after"] == "所列 5 笔样本的中位数为 30 毫秒。"
        assert (
            trajectory.parse_report({"result": pending.content})["root_causes"][0]["explains"] == edit["after"]
        )
    assert raw == before


@pytest.mark.parametrize("blocked", [0, 1])
def test_rejecting_one_exact_pair_cannot_promote_another_unsigned_candidate(blocked):
    items = [_item("中位约20ms")]
    items.insert(blocked, _item("中位20ms"))
    raw = record(*items)
    view, draft = _local(raw)
    assert len(view["items"]) == 2
    [edit] = draft["edits"]
    assert edit["field"] == f"root_causes.{1 - blocked}.explains"
    assert decision_series.preview(raw["messages"][-1]) is None


def test_existing_one_field_draft_is_rechecked_even_if_it_matches_the_old_rule(monkeypatch):
    raw = record(_item("中位20ms"))
    with monkeypatch.context() as old:
        old.setattr(reported_series, "both_exact", lambda _: False)
        _, previous = _local(raw)
        assert previous["edits"][0]["code"] == "series_median"
    with pytest.raises(ValueError, match="draft does not match"):
        wording.preview(raw, previous)


def test_private_arithmetic_survives_without_a_one_field_replacement(tmp_path):
    raw = record(_item("中位20ms"))
    src, batch, path = prepare_one(tmp_path, raw)
    assert load(src) == raw and not path.exists()
    assert not (batch / "local" / "wording.md").exists()
    note = (batch / "local" / "series.md").read_text(encoding="utf8")
    assert all(
        piece in note
        for piece in ("请一起核对两处", "root_causes.0.cause", "root_causes.0.explains", "30 毫秒")
    )
    assert PRIVATE not in note
