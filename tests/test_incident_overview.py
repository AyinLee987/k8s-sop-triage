"""Single-report landing page. Only manufactured records, local tools and synthetic samples."""

import re
from copy import deepcopy

import pytest
from test_alert_review import alert, receiver
from test_log_coverage import POD, PRIVATE, page, record
from test_reported_series import record as series
from test_reported_series import root
from test_route_sample_proof import case
from test_sample_match import SECRET, twin
from test_trajectory_draft import load, prepare_one, save

from scripts import trajectory_draft, trajectory_review
from triage import incident_overview, reviewer, trajectory, wording


def _page(batch):
    private = batch / "local"
    text = (private / "overview.md").read_text(encoding="utf8")
    targets = re.findall(r"\]\(([^)]+)\)", text)
    assert targets and all(
        (private / link).is_file() and (private / link).resolve().is_relative_to(private.resolve())
        for link in targets
    )
    assert not any(
        x in text
        for x in (
            POD,
            PRIVATE,
            SECRET,
            "internal-call",
            "before_digest",
            "tool_call_id",
            "incident.json",
            "never-copy-the-report",
        )
    )
    return text


def test_overview_uses_actual_visibility_and_keeps_parallel_tool_numbers(tmp_path):
    raw = record([page(omitted=77), page(omitted=31)], [page(omitted=77)])
    before = deepcopy(raw)
    src, batch, spec = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert "#1（第 1 轮发起，第 2 轮可见）" in text
    assert "#2（第 1 轮发起，第 2 轮可见）" in text
    assert "#3（第 2 轮发起，第 3 轮可见）" in text
    assert "省略 77 行" in text and "省略 31 行" in text and "不能相加" in text
    assert "not_causes.0.why" in text and "日志无错误" not in text
    assert load(src) == before
    ticket = spec.parent.name
    assert load(batch / "packets" / f"{ticket}.json") == reviewer.packet(trajectory.review(before), ticket)


def test_changing_the_landing_page_never_authorizes_a_draft(tmp_path):
    raw = record([page()])
    src, batch, spec = prepare_one(tmp_path, raw)
    assert "没有可单独修订" in _page(batch)
    assert not spec.exists()
    (batch / "local/overview.md").write_text("forged", encoding="utf8")
    assert wording.preview(raw, None) is None
    assert trajectory_draft.materialize(src, batch, tmp_path / "draft")["fields"] == 0


@pytest.mark.parametrize("with_logs", [True, False])
@pytest.mark.parametrize("mode", ["same", "different", "unavailable"])
def test_same_record_needs_a_measured_matrix_for_a_counterexample(tmp_path, with_logs, mode):
    raw, matching = twin(True, with_logs=with_logs)
    other, counter = twin(False, with_logs=with_logs)
    assert raw == other
    sample = {"same": matching, "different": counter, "unavailable": None}[mode]
    src, batch, spec = prepare_one(tmp_path, raw, sample=sample)
    text = _page(batch)
    assert ("用同轮样本复验" in text) == ("1 笔来自其他接口" in text) == spec.exists() == (mode == "different")
    assert "3/6 个超 180ms 请求全部是下单" not in text and load(src) == raw
    if spec.exists():
        with pytest.raises(ValueError):
            wording.preview(raw, load(spec))


def test_conflicting_route_sample_is_not_promoted(tmp_path):
    raw, _ = case(True)
    _, conflict = case(False)
    _, batch, _ = prepare_one(tmp_path, raw, sample=conflict)
    text = _page(batch)
    assert "样本核对未通过" in text and "用同轮样本复验" not in text


def test_held_arithmetic_shows_locations_and_the_recomputed_value(tmp_path):
    raw = series(root(cause="延迟 129–207ms（中位149ms）"))
    _, batch, spec = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert all(
        k in text for k in ["请一起核对两处", "root_causes.0.cause", "root_causes.0.explains", "160 毫秒"]
    )
    assert not spec.exists()


@pytest.mark.parametrize(
    "raw,phrase",
    [
        ({"record_only": True}, "只记录告警"),
        ({"error": "private"}, "暂缓生成"),
        ({"result": "untrusted"}, "暂缓生成"),
    ],
)
def test_incomplete_records_do_not_imply_a_clean_diagnosis(tmp_path, raw, phrase):
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert phrase in text and "private" not in text and "untrusted" not in text


def test_receiver_publishes_once_and_does_not_reopen_or_rewrite_incident(tmp_path):
    calls = []
    rx = receiver(tmp_path, calls)
    _, name = rx.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / name
    text = _page(folder / "review")
    assert "PRIVATE" not in text and "调用工具 1 次" in text
    before = {f: f.read_bytes() for f in folder.rglob("*") if f.is_file()}
    assert trajectory_review.publish_incident(folder) == "exists"
    assert before == {f: f.read_bytes() for f in folder.rglob("*") if f.is_file()}
    assert calls == [True]


def test_two_incidents_do_not_overwrite_a_shared_page(tmp_path):
    source = tmp_path / "records"
    source.mkdir()
    for i in range(2):
        save(source / f"FL01-r{i + 1}.json", record([page(omitted=i)]))
    batch = tmp_path / "batch"
    trajectory_review.prepare(source, batch)
    assert not (batch / "local/overview.md").exists()
    assert len(list((batch / "local").glob("*/review.md"))) == 2


@pytest.mark.parametrize("ticket", ["../other", "label)", "A" * 32, "f" * 31, None])
def test_detail_links_are_limited_to_local_ticket_names(ticket):
    with pytest.raises(ValueError):
        incident_overview.markdown({}, {}, None, {}, ticket=ticket)


@pytest.mark.parametrize("logs", [False, True])
def test_original_summary_permits_rebuilding_a_draft_but_is_not_a_new_raw_sample(tmp_path, logs):
    from test_review_wording_matrix import _matrix_batch

    src, batch, spec, samples = _matrix_batch(tmp_path, logs=logs)
    text = _page(batch)
    assert "1 笔来自其他接口" in text and "采集时保存的本地汇总" in text
    assert "未逐笔重查原始样本" in text and "用同轮样本复验" not in text
    assert "重建草稿需提供同一份采集汇总目录" in text
    assert spec.exists() and str(samples) not in text
    with pytest.raises(ValueError):
        trajectory_draft.materialize(src, batch, tmp_path / "without")
    assert not (tmp_path / "without").exists()
    result = trajectory_draft.materialize(src, batch, tmp_path / "using", sample_dir=samples)
    assert result["fields"] == 1


@pytest.mark.parametrize("omitted", [0, 1, 77, 1999])
@pytest.mark.parametrize("argument", ["filter", "exclude_filter"])
def test_separate_filtering_from_page_limits_and_never_publish_the_filter(tmp_path, omitted, argument):
    raw = record([page(total=2000, omitted=omitted, **{argument: "private-query"})])
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch)
    expected = 1 + omitted
    if expected < 2000:
        assert f"筛选前 2000 行，筛选后 {expected} 行，少了 {2000 - expected} 行" in text
    else:
        assert "少了" not in text
    if omitted:
        assert f"本页展示 1 行，另省略 {omitted} 行" in text
    else:
        assert "筛选结果中的 1 行均已展示" in text and "省略 0 行" not in text
    assert "不能当作请求数" in text and "private-query" not in text


def test_display_limit_is_in_visibility_order_and_repeated_pages_are_marked(tmp_path):
    args = page(omitted=77, total=104, exclude_filter="null")
    raw = record([args], [args], [page(total=2000, filter="ok")], [page(omitted=321)])
    raw["tool_calls"].reverse()
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch).partition("## 用来排除服务")[2]
    assert text.index("调用 #4") < text.index("调用 #3") < text.index("调用 #2")
    assert "筛选前 104 行，筛选后 78 行，少了 26 行" in text
    assert "排除条件为字符串 null" in text and text.count("另省略 77 行") == 1
    assert "参数、可见行和计数与 #4 相同" in text
    assert "其余 1 次调用" in text and "省略 321 行" not in text
    assert "省略 321 行" in (batch / "local/coverage.md").read_text(encoding="utf8")


@pytest.mark.parametrize("reverse,call", [(False, 1), (True, 3)])
def test_currency_pair_links_only_the_verified_home_and_order(tmp_path, reverse, call):
    from test_currency_draft import bound
    from test_currency_timing import HOME_ID

    raw = bound(reverse=reverse)
    orig = deepcopy(raw)
    _, out, _ = prepare_one(tmp_path, raw)
    page = _page(out)
    assert "第 2 轮" in page and "root_causes.0.evidence.1" in page
    assert f"发出 #1，回包 #3，归档调用 #{call}" in page
    assert "782.000 毫秒" in page and "未展示的并发首页" in page
    assert "[查看三页证据](currency.md)" in page
    assert HOME_ID[:8] not in page and "private" not in page and "03:04:" not in page
    assert raw == orig


def test_currency_pair_requires_agreement_on_all_receipts():
    from test_currency_draft import bound

    from triage import currency_timing

    raw = bound()
    trace = trajectory.review(raw)
    note = currency_timing.inspect(raw, trace)
    ordinals = incident_overview._log_ordinals(raw)
    currency = incident_overview._currency
    assert currency(raw, trace, note, ordinals)
    for k in ("frontend", "checkout", "currency"):
        swapped = ordinals.copy()
        swapped[note[k]["call"]] = (1, 1)
        assert not currency(raw, trace, note, swapped)
    assert not currency(raw, trace, dict(note, order_to_home_ms=1), ordinals)
    assert not currency(dict(raw, num_compactions=1), trace, note, ordinals)
    assert not currency(dict(raw, result="different"), trace, note, ordinals)
