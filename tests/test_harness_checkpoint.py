import csv
import json
import shutil

import pytest

from scripts import harness_checkpoint as report


def test_generated_checkpoint_matches_checked_in_copy():
    assert report.checkpoint() == (report.ROOT / "HARNESS_CHECKPOINT.md").read_text(
        encoding="utf8"
    )


def test_currency_recovery_is_not_a_gain_over_the_simple_rule():
    observed = report.currency_observation(report.ROOT)
    assert "944/1,920" in observed and "5/61" in observed
    assert "降为 2/4" in observed and "净增 0" in observed


def test_missing_self_review_does_not_erase_the_registered_drafts():
    observed = report.phase_observation(report.ROOT)
    assert "6/20 题" in observed
    assert "120 份登记稿" in observed and "39 份终稿" in observed
    assert "11/20 次" in observed and "另一次超时" in observed


def test_optional_service_query_is_distinct_from_diagnosis():
    observed = report.resource_observation(report.ROOT)
    assert "规则再次从 6/10 到 10/10" in observed
    assert "交换称呼并反转菜单" in observed
    assert "命中服务不代表查明原因" in observed


def test_receiver_distinguishes_probe_success_from_location():
    paragraph = report.receiver_observation(report.ROOT)
    assert "264 笔模拟订单" in paragraph
    assert "没有一次超过 100 毫秒" in paragraph
    assert "6/10 到 10/10" in paragraph and "12 个对照中未误指" in paragraph
    assert "只验证了这批数据" in paragraph


def test_rollout_counts_do_not_turn_missing_records_into_model_errors():
    text = report.rollout_observations(report.ROOT)
    assert "1,334 次" in text and "209 次未留下成功摘要" in text
    assert "197 次" in text and "不能说 209 次都是编造" in text
    assert "32 次查询" in text and "21 次查日志" in text
    assert "第二稿仍沿用" in text


def test_latest_results_distinguish_the_target_and_the_probe_duration():
    claims = report.health_location_observation(report.ROOT)
    assert "24 份旧稿" in claims and "直接问命中 8/9，逐轮核对命中 7/9" in claims
    assert "上限后均为 8/9" in claims and "第 18 轮，却都选错了复查对象" in claims
    probes = report.catalog_live_observation(report.ROOT)
    assert "432 次商品查询和 117 次存活检查全部成功" in probes
    assert "27/27" in probes and "0/90" in probes and "不能据此证明网络故障" in probes


def test_extra_reading_and_checkout_lookup_are_separate():
    text = report.exclusion_lookup_observation(report.ROOT)
    assert len(text) <= 140
    assert "最多列 3 处" in text and "各多读 30 条" in text
    assert "24 份中的 1 份触发" in text and "首行就找回了原句" in text
    assert "遮住结算日志后提醒消失，改遮推荐日志后仍在" in text


@pytest.mark.parametrize(
    "fault",
    ["overlap", "target", "rank", "alert", "name", "position", "basis", "control"],
)
def test_checkout_lookup_requires_the_same_skipped_passage_and_controls(
    tmp_path, fault
):
    scope = "HEALTH_SCOPE_LOCATIONS.csv"
    lookup = "EXCLUSION_LOOKUP.json"
    alerts = "EXCLUSION_TRIGGERS.json"
    for name in (scope, lookup, alerts):
        shutil.copyfile(report.ROOT / name, tmp_path / name)
    if fault in ("overlap", "target", "rank"):
        changes = {
            "overlap": {"start": "6924", "valid": "0", "size": "250"},
            "target": {"same_target": "1"},
            "rank": {"rank": "4"},
        }
        _alter_reading(
            tmp_path, scope, {"id": "12", "arm": "B", "rank": "2"}, changes[fault]
        )
    elif fault in ("name", "position"):
        path = tmp_path / lookup
        data = json.loads(path.read_text(encoding="utf8"))
        ranked = data[11]["groups"][5]["C"]
        if fault == "name":
            ranked[0][3].remove("productcatalogservice")
        else:
            ranked[0], ranked[1] = ranked[1], ranked[0]
        path.write_text(json.dumps(data), encoding="utf8")
    else:
        path = tmp_path / alerts
        data = json.loads(path.read_text(encoding="utf8"))
        if fault == "alert":
            data[11]["groups"] = [5]
        elif fault == "basis":
            data[11]["test"]["basis"]["groups"] = [6]
        else:
            data[11]["test"]["control"]["same"] = False
        path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        report.exclusion_lookup_observation(tmp_path)


@pytest.mark.parametrize(
    ("paper", "changes"),
    [
        ("12", {"turn": "19"}),
        ("12", {"same_target": "1"}),
        ("12", {"action": "keep"}),
        ("5", {"size": "240"}),
        ("5", {"start": "0"}),
        ("19", {"same_target": "0"}),
    ],
)
def test_health_location_requires_the_original_position_and_target(
    tmp_path, paper, changes
):
    refs = "HEALTH_EXCLUSIONS.csv"
    shutil.copyfile(report.ROOT / refs, tmp_path / refs)
    _alter_reading(tmp_path, "HEALTH_LOCATIONS.csv", {"id": paper, "arm": "B"}, changes)
    with pytest.raises(ValueError):
        report.health_location_observation(tmp_path)


@pytest.mark.parametrize(
    "fault", ["duplicate", "failure", "late", "probe", "bucket", "arm"]
)
def test_catalog_live_requires_paired_calls_and_probe_counts(tmp_path, fault):
    name = "CATALOG_LIVE.json"
    data = json.loads((report.ROOT / name).read_text(encoding="utf8"))
    window = data[1]
    row = next(r for r in window["rows"] if r[:2] == ["A", 1])
    probe = window["after"]["values"]["A"]
    if fault == "duplicate":
        row[1] = 2
    elif fault == "failure":
        row[4] = False
    elif fault == "late":
        row[3] = 100_000_001
    elif fault == "probe":
        probe["failed"] = 1
    elif fault == "bucket":
        probe["le"] += 1
    else:
        window["delay"] = "B"
    (tmp_path / name).write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        report.catalog_live_observation(tmp_path)


def test_cart_handoff_has_no_observed_self_correction():
    text = report.cart_live_observation(report.ROOT)
    assert len(text) <= 170
    assert "216 次业务读取和 183 次存活检查均成功" in text
    assert "42/42" in text and "0/141" in text
    assert "去重后 17 份材料" in text and "12 份缺" in text
    assert "未猜测两端快慢" in text and "不能算自纠成功" in text


@pytest.mark.parametrize(
    "fault",
    [
        "call",
        "reads",
        "coverage",
        "probe",
        "bucket",
        "delay",
        "mask",
        "swap",
        "missing",
        "duplicate",
        "guess",
        "network",
        "review",
        "wording",
        "follow",
    ],
)
def test_cart_handoff_requires_valid_windows_masks_and_first_drafts(tmp_path, fault):
    shutil.copyfile(report.ROOT / "CART_LIVENESS.json", tmp_path / "CART_LIVENESS.json")
    live = "CART_LIVE_PAIR.json"
    handoff = "CART_PROBE_HANDOFF.json"
    windows = json.loads((report.ROOT / live).read_text(encoding="utf8"))
    drafts = json.loads((report.ROOT / handoff).read_text(encoding="utf8"))
    w = windows[1]
    probe = w["after"]["values"]["C"]
    masked = drafts[2]
    if fault == "call":
        w["payload"][-1][3][-1] = False
    elif fault == "reads":
        w["payload"][-2][3] -= 1
    elif fault == "coverage":
        w["completed"] = False
    elif fault == "probe":
        probe["failed"] = 1
    elif fault == "bucket":
        probe["le"] += 1
    elif fault == "delay":
        w["delay"] = "R"
    elif fault == "mask":
        masked["source"][0][1] = "R"
    elif fault == "swap":
        # Both answers are "unknown", but they were reviewed against opposite masks.
        masked["source"], drafts[8]["source"] = drafts[8]["source"], masked["source"]
    elif fault == "missing":
        masked["source"].pop()
    elif fault == "duplicate":
        masked["A"]["input"] = drafts[0]["A"]["input"]
    elif fault == "guess":
        masked["A"]["answer"]["comparison"] = "redis_only"
    elif fault == "network":
        drafts[4]["A"]["answer"]["network"] = "redis"
    elif fault == "review":
        masked["A"]["contradiction"] = True
    elif fault == "wording":
        masked["A"]["answer"]["reason"] = "可以排除购物车路径。"
    else:
        masked["C"] = masked["A"]
    (tmp_path / live).write_text(json.dumps(windows), encoding="utf8")
    (tmp_path / handoff).write_text(json.dumps(drafts), encoding="utf8")
    with pytest.raises(ValueError):
        report.cart_live_observation(tmp_path)


@pytest.mark.parametrize(
    "column", ["exact_at_stage", "a_material", "unchanged_cause", "bound", "coverage"]
)
def test_paged_evidence_cannot_conflate_matched_quotes_and_real_errors(
    tmp_path, column
):
    for name in (
        "PAGED_HANDOFF.csv",
        "PAGED_HANDOFF_REVIEW.csv",
        "INCIDENT_FAILURE_BOUNDS.json",
    ):
        shutil.copyfile(report.ROOT / name, tmp_path / name)
    if column == "bound":
        path = tmp_path / "INCIDENT_FAILURE_BOUNDS.json"
        data = json.loads(path.read_text(encoding="utf8"))
        data["arms"][2]["other_failure_bounds"] = [0, 0]
        path.write_text(json.dumps(data), encoding="utf8")
    elif column == "coverage":
        _alter_reading(
            tmp_path,
            "PAGED_HANDOFF.csv",
            {"label": "M", "stage": "report"},
            {"covered_lines": "1"},
        )
    else:
        _alter_reading(
            tmp_path,
            "PAGED_HANDOFF_REVIEW.csv",
            {"draft": "R", "stage": "report"},
            {column: "1" if column == "a_material" else "0"},
        )
    with pytest.raises(ValueError):
        report.paged_observation(tmp_path)


@pytest.mark.parametrize(
    "field,change",
    [("elapsed_ns", "9999999999"), ("late_ns", "100000001"), ("arm", "C")],
)
def test_recheck_repair_chart(tmp_path, field, change):
    shutil.copyfile(report.ROOT / "SLOW_PHASES.csv", tmp_path / "SLOW_PHASES.csv")
    _alter_reading(
        tmp_path, "SLOW_READS.csv", {"stage": "1", "seq": "1"}, {field: change}
    )
    with pytest.raises(ValueError, match="product timings"):
        report.slow_observation(tmp_path)


def test_missing_witness_is_not_a_failed_answer(tmp_path):
    for name in (
        "INCIDENT_COPY.json",
        "PROBE_REFERENCE.json",
        "INCIDENT_HANDOFFS.csv",
        "ROW_DELIVERY.csv",
        "REJECTED_ORDER.csv",
        "REJECTION_HANDOFF.csv",
    ):
        shutil.copyfile(report.ROOT / name, tmp_path / name)
    _alter_reading(tmp_path, "LARGE_DELIVERY.csv", {"session": "03"}, {"exact": "101"})
    with pytest.raises(ValueError, match="witnesses"):
        report.replay_observation(tmp_path)


def test_recent_outcomes_distinguish_visibility_from_wrong_decisions():
    orders = report.order_pair_observation(report.ROOT)
    assert "444 毫秒" in orders and "1/16" in orders and "四稿都没改" in orders
    notes = report.note_position_observation(report.ROOT)
    assert "一次并行" in notes and "7/7" in notes
    cases = report.symptom_arrival_observation(report.ROOT)
    assert "3 份摘要" in cases and "两名读者均未见" in cases


@pytest.mark.parametrize(
    ("session", "changes"),
    [
        ("01", {"first_extra": "2"}),
        ("01", {"extra": "1110"}),
        ("01", {"issues": "1"}),
        ("06", {"correct": "0011"}),
        ("06", {"shown": "1"}),
    ],
)
def test_order_trajectory_must_identify_the_same_unresolved_mistake(
    tmp_path, session, changes
):
    name = "EMPTY_CART_INTERVAL.csv"
    shutil.copyfile(report.ROOT / name, tmp_path / name)
    _alter_reading(tmp_path, "ORDER_HANDOFF.csv", {"session": session}, changes)
    with pytest.raises(ValueError):
        report.order_pair_observation(tmp_path)


def test_order_interval_requires_the_currency_match(tmp_path):
    _alter_reading(
        tmp_path,
        "EMPTY_CART_INTERVAL.csv",
        {"run": "FL02-r1"},
        {"with_currency": "90418581"},
    )
    with pytest.raises(ValueError, match="original order"):
        report.order_pair_observation(tmp_path)


@pytest.mark.parametrize(
    ("session", "changes"),
    [
        ("1", {"note": "1"}),
        ("2", {"separate": "0"}),
        ("4", {"a": "D"}),
        ("5", {"a": "D", "b": "D"}),
    ],
)
def test_note_needs_separate_reads_and_both_raters(tmp_path, session, changes):
    _alter_reading(
        tmp_path, "DISPATCH_NOTE_POSITIONS.csv", {"session": session}, changes
    )
    with pytest.raises(ValueError, match="note"):
        report.note_position_observation(tmp_path)


@pytest.mark.parametrize(
    "changes",
    [
        {"primary": "0"},
        {"errors": "0"},
        {"first_5xx": "3"},
        {"last_5xx": "1"},
        {"end_5xx": "0"},
    ],
)
def test_symptoms_need_both_classes_and_earlier_batches(tmp_path, changes):
    _alter_reading(tmp_path, "SYMPTOM_ARRIVALS.csv", {"case": "FL09-r2"}, changes)
    with pytest.raises(ValueError, match="symptom"):
        report.symptom_arrival_observation(tmp_path)


def test_symptom_decisions_cannot_be_inferred_from_observations_alone(tmp_path):
    name = "SYMPTOM_ARRIVALS.csv"
    shutil.copyfile(report.ROOT / name, tmp_path / name)
    (tmp_path / "HARNESS_TRANSFER.md").write_text("", encoding="utf8")
    with pytest.raises(ValueError, match="decision review"):
        report.symptom_arrival_observation(tmp_path)


@pytest.mark.parametrize(
    ("target", "field", "value"),
    [
        ("CONTRARY_DISPLAY", "field", "unseen"),
        ("SHIFT_ACCESS", "event", "7" * 64),
        ("SHIFT_ACCESS", "both", "1"),
        ("SHIFT_ACCESS", "full", "1"),
        ("SHIFT_ACCESS", "prior", "0"),
        ("SHIFT_HANDOFF", "trial", "2"),
    ],
)
def test_shift_readings_join_by_actual_event(tmp_path, target, field, value):
    summary = report.handoff_observation(report.ROOT)
    assert "7/12" in summary and "0/7" in summary
    for name in ("CONTRARY_EDIT", "CONTRARY_DISPLAY", "SHIFT_HANDOFF", "SHIFT_ACCESS"):
        path = tmp_path / f"{name}.csv"
        if name != target:
            shutil.copyfile(report.ROOT / path.name, path)
            continue
        with (report.ROOT / path.name).open(newline="", encoding="utf8") as fp:
            rows = list(csv.DictReader(fp))
        assert rows[0][field] != value
        rows[0][field] = value
        with path.open("w", encoding="utf8", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    with pytest.raises(ValueError):
        report.handoff_observation(tmp_path)


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("events", ""),
        ("first_wrong", "2"),
        ("located", "0"),
        ("quote", "open"),
        ("full", "0"),
        ("len4", "300"),
    ],
)
def test_caller_recall_needs_more_than_a_matching_fragment(
    tmp_path, field, replacement
):
    name = "SHIFT_LOCALIZATION.csv"
    with (report.ROOT / name).open(encoding="utf8", newline="") as fp:
        rows = list(csv.DictReader(fp))
    (hit,) = (r for r in rows if r["full"] == "1")
    hit[field] = rows[0]["events"] if field == "events" else replacement
    with (tmp_path / name).open("w", encoding="utf8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with pytest.raises(ValueError):
        report.first_person_observation(tmp_path)


def test_self_localization_distinguishes_initial_reading_from_later_repair():
    caller = report.first_person_observation(report.ROOT)
    assert all(k in caller for k in ("9/14", "5/14", "1/14", "8 份原本写对"))
    summary = report.checkout_observation(report.ROOT)
    assert "24 次交班" in summary and summary.count("16/16") == 2
    assert "无法比较" in summary


def _alter_reading(folder, name, where, changes):
    with (report.ROOT / name).open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    row = next(r for r in rows if where.items() <= r.items())
    assert not changes.items() <= row.items()
    row.update(changes)
    with (folder / name).open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize(
    "changes",
    [
        {"early": "gap"},
        {"known_from": "1"},
        {"events": "0" * 64},
        {"valid": "0"},
        {"a_d2": "W", "agreed_d2": "?"},
        {"a_d2": "U", "b_d2": "U", "agreed_d2": "U"},
        {"corrected": "1"},
    ],
)
def test_checkout_summary_requires_both_readings_on_the_first_available_screen(
    tmp_path, changes
):
    _alter_reading(
        tmp_path, "CHECKOUT_SELF_REVIEW.csv", {"session": "02", "topic": "gap"}, changes
    )
    with pytest.raises(ValueError):
        report.checkout_observation(tmp_path)


def test_checkpoint_separates_self_correction_from_unverified_request_links():
    opening = report.checkpoint().split("### 值班时")[0]
    assert (
        "同一份下单调查的 24 个会话" in opening and "2 次找准首错稿号和原句" in opening
    )
    assert "仅 1 次到最后复核才纠正" in opening and "不能据此估算自纠率" in opening
    assert "24 份 Holmes 旧报告" in opening and "11 份需补查" in opening
    assert "5/8 题" in opening and "9 份用时差定位慢段" in opening
    assert "不能据此认定实际串单" in opening


@pytest.mark.parametrize(
    ("session", "topic", "changes"),
    [
        ("02", "quote", {"visible": "1"}),
        ("02", "quote", {"reported": "1"}),
        ("02", "quote", {"overlap": "0"}),
        ("02", "quote", {"a": "NFXF"}),
        ("02", "quote", {"a": "NXFF", "b": "NXFF", "state": "-XFF", "review": "kept"}),
        ("03", "shipping", {"located": "1", "retained": "1"}),
        ("18", "interval", {"review": "over"}),
        ("18", "interval", {"facts_b": "1110"}),
        ("18", "interval", {"retained": "0"}),
    ],
)
def test_checkout_retractions_need_first_quote_and_distinct_revision_stages(
    tmp_path, session, topic, changes
):
    source = report.ROOT / "CHECKOUT_SELF_REVIEW.csv"
    shutil.copyfile(source, tmp_path / source.name)
    _alter_reading(
        tmp_path,
        "CHECKOUT_RETRACTIONS.csv",
        {"session": session, "topic": topic},
        changes,
    )
    with pytest.raises(ValueError):
        report.checkout_retraction_observation(tmp_path)


@pytest.mark.parametrize(
    ("run", "changes"),
    [
        ("FL02-r1", {"review": "segment"}),
        ("FL02-r3", {"overlap": "1"}),
        ("FL03-r2", {"parse": "complete"}),
        ("FL04-r1", {"b_grade": "P"}),
        ("FL07-r2", {"a_basis": "K"}),
        ("FL09-r2", {"review": "segment"}),
        ("FL10-r2", {"b_decision_start": "-1", "b_decision_end": "-1"}),
        ("FL10-r3", {"a_end": "5912"}),
    ],
)
def test_request_link_counts_need_both_readings_and_event_review(
    tmp_path, run, changes
):
    source = report.ROOT / "INTERFACE_CLAIMS.csv"
    shutil.copyfile(source, tmp_path / source.name)
    _alter_reading(tmp_path, "REQUEST_LINKS.csv", {"run": run}, changes)
    with pytest.raises(ValueError):
        report.request_link_observation(tmp_path)


def test_window_summary_separates_wording_from_known_historical_claims():
    summary = report.window_observation(report.ROOT)
    assert "90 行日志" in summary and "至多 88 行" in summary
    assert "4/5" in summary and "5/5" in summary and "1 份无效" in summary
    assert "0/18" in summary and "16/18" in summary and "误报 1/18" in summary


@pytest.mark.parametrize(
    ("ledger", "where", "change"),
    [
        ("COUNT_CLAIMS", {"case": "FL04-r2", "call": "35"}, {"available": "1"}),
        ("COUNT_CLAIMS", {"case": "FL09-r1", "call": "20"}, {"max_in_window": "7046"}),
        ("TEXT_REVIEW", {"case": "FL05-r2"}, {"valid": "1"}),
        ("TEXT_REVIEW", {"case": "FL04-r2"}, {"model_pages": "35|35"}),
        ("TEXT_REVIEW", {"case": "FL04-r2"}, {"quotes": "1"}),
        ("TEXT_REVIEW", {"case": "FL09-r1"}, {"rule_aligned": "20"}),
        ("TEXT_REVIEW", {"case": "a10"}, {"model_pages": "0"}),
        ("TEXT_REVIEW", {"case": "a06"}, {"target": "0"}),
    ],
)
def test_window_summary_checks_source_pages_and_replays_new_wording(
    tmp_path, ledger, where, change
):
    target = f"WINDOW_{ledger}.csv"
    for name in (
        "TEXT_A.json",
        "TEXT_B.json",
        "TEXT_C.json",
        "TEXT_EXTRACTIONS.json",
        "COUNT_CLAIMS.csv",
        "TEXT_REVIEW.csv",
    ):
        file = "WINDOW_" + name
        if file != target:
            shutil.copyfile(report.ROOT / file, tmp_path / file)
    _alter_reading(tmp_path, target, where, change)
    with pytest.raises(ValueError):
        report.window_observation(tmp_path)


def test_edit_checkpoint_counts_paired_repeats_and_collapses_repeated_claims():
    summary = report.window_edit_observation(report.ROOT)
    assert summary.count("8/8") == 2 and "4 份旧稿" in summary
    assert "5 条说法" in summary and "8 处" in summary
    assert "事后另查" in summary and "4 份改稿" in summary


@pytest.mark.parametrize(
    ("case", "change"),
    [
        ("FL04-r1", {"repeat": "3"}),
        ("FL04-r1", {"proof": "missing"}),
        ("FL04-r1", {"marked": "9|45"}),
        ("FL04-r1", {"positions": "9|45", "lines_changed": "9|45", "changes": "2"}),
        ("FL04-r1", {"u": "CCU-100"}),
        ("FL04-r1", {"v": "CCC-110"}),
        ("FL10-r3", {"lines_changed": "37"}),
        ("FL10-r3", {"unmarked_ok": "0"}),
        ("FL04-r2", {"claims_ok": "1"}),
        ("FL03-r2", {"arm": "B"}),
        ("FL03-r2", {"status": "edited"}),
    ],
)
def test_edit_summary_requires_both_readers_and_all_lines_at_each_trial(
    tmp_path, case, change
):
    source = report.ROOT / "WINDOW_TEXT_REVIEW.csv"
    shutil.copyfile(source, tmp_path / source.name)
    _alter_reading(
        tmp_path,
        "WINDOW_COUNT_EDITS.csv",
        {"case": case, "arm": "A", "repeat": "1"},
        change,
    )
    with pytest.raises(ValueError):
        report.window_edit_observation(tmp_path)


def test_joint_review_separates_exact_quotes_final_quality_and_tool_scope():
    summary = report.combined_observation(report.ROOT)
    assert "43 条引文" in summary and "无法估计定位率" in summary
    assert "10/12" in summary and "360 字" in summary and "6/12" in summary
    assert "15/24" in summary and "0/24" in summary and "未执行" in summary


@pytest.mark.parametrize(
    ("ledger", "session", "topic", "change"),
    [
        ("HANDOFF", "01", "R", {"issues": "2-"}),
        ("HANDOFF", "02", "P", {"final_complete": "1"}),
        ("HANDOFF", "03", "P", {"characters": "358|358|358|365"}),
        ("HANDOFF", "07", "R", {"first": "1"}),
        ("HANDOFF", "01", "P", {"u": "F11F10F10F10|W00|R", "v": "F11F10F10F10|W00|R"}),
        ("HANDOFF", "01", "P", {"u": "F11F10F10F10|-|R"}),
        ("TOOLS", "01", "P", {"events": "2" * 64}),
        ("TOOLS", "02", "P", {"a_status": "counts"}),
        ("TOOLS", "03", "R", {"a_status": "counts", "a_time": "current"}),
        ("TOOLS", "05", "P", {"b_time": "matched"}),
        ("TOOLS", "05", "P", {"b_end": "360"}),
        ("TOOLS", "05", "P", {"before": "1"}),
        ("TOOLS", "05", "P", {"added": "0"}),
        ("TOOLS", "05", "P", {"overlap": "0"}),
    ],
)
def test_joint_review_requires_paired_evidence_and_same_action(
    tmp_path, ledger, session, topic, change
):
    other = "TOOLS" if ledger == "HANDOFF" else "HANDOFF"
    path = report.ROOT / f"COMBINED_{other}.csv"
    shutil.copyfile(path, tmp_path / path.name)
    _alter_reading(
        tmp_path, f"COMBINED_{ledger}.csv", {"session": session, "topic": topic}, change
    )
    with pytest.raises(ValueError):
        report.combined_observation(tmp_path)


@pytest.mark.parametrize("fault", ["aggregate", "identity", "range"])
def test_cfs_checkpoint_requires_opposite_verified_load_cases(tmp_path, fault):
    name = "CFS_PERIOD_REPLAY.json"
    summary = report.cfs_observation(report.ROOT)
    assert "80.56%" in summary and "76.27%" in summary and "采样窗口" in summary
    data = json.loads((report.ROOT / name).read_text(encoding="utf8"))
    pair = data["pods"]["app-only"]
    if fault == "aggregate":
        data["table"]["app-only"][0] -= 1
    elif fault == "identity":
        pair["server"], pair["shipper"] = pair["shipper"], pair["server"]
    else:
        pair["server"]["process"] = pair["server"]["process"][:3]
    (tmp_path / name).write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        report.cfs_observation(tmp_path)


def test_restricting_caller_claims_leaves_no_second_draft_first_errors():
    summary = report.direct_caller_observation(report.ROOT)
    assert (
        "14 次判错" in summary and "仅 7 次" in summary and "首错全在第一稿" in summary
    )
    assert "不能用这批数据比较" in summary


@pytest.mark.parametrize(
    ("session", "change"),
    [
        ("01", {"old_first": "1"}),
        ("01", {"reported": "0"}),
        ("01", {"a2": "phase"}),
        ("01", {"b2": "single_rec"}),
        ("03", {"strict1": "no"}),
        ("03", {"first": "2"}),
        ("12", {"a1": "mixed", "b1": "mixed"}),
        ("12", {"linked_first": "2"}),
        ("19", {"a2": "cross_rec", "b2": "cross_rec"}),
    ],
)
def test_revised_caller_counts_use_both_votes_and_the_original_session(
    tmp_path, session, change
):
    source = report.ROOT / "SHIFT_LOCALIZATION.csv"
    shutil.copyfile(source, tmp_path / source.name)
    _alter_reading(tmp_path, "CALLER_CLAIMS.csv", {"session": session}, change)
    with pytest.raises(ValueError):
        report.direct_caller_observation(tmp_path)


def test_quota_comparison_retains_unpassed_checks_and_the_separate_sample():
    summary = report.quota_observation(report.ROOT)
    assert "85–102 ms" in summary and "QUOTA_CROSS.svg" in summary
    assert (
        "2 组前后半" in summary
        and "9 组均缺父级" in summary
        and "另查 15 个" in summary
    )


@pytest.mark.parametrize(
    "fault", ["arm", "counts", "drift", "requests", "chart", "path"]
)
def test_quota_checkpoint_needs_the_same_measurements_and_failed_gates(tmp_path, fault):
    for name in ("QUOTA_CROSS.svg", "HARNESS_TRANSFER.md"):
        shutil.copyfile(report.ROOT / name, tmp_path / name)
    src = report.ROOT / "QUOTA_CROSS.json"
    data = json.loads(src.read_text(encoding="utf8"))
    unstable = next(r for r in data if r["phase"] == 0 and r["arm"] == "side")
    if fault == "arm":
        unstable["arm"] = "base"
    elif fault == "counts":
        unstable["members"]["server"]["counts"][0] += 1
    elif fault == "drift":
        for b in unstable["reader"][6:30]:
            b["elapsed_us"] = [95000] * 6
    elif fault == "requests":
        unstable["reader"][7]["ok"] = 5
    elif fault == "chart":
        (tmp_path / "QUOTA_CROSS.svg").write_text("<svg/>", encoding="utf8")
    else:
        (tmp_path / "HARNESS_TRANSFER.md").write_text("", encoding="utf8")
    (tmp_path / src.name).write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        report.quota_observation(tmp_path)


def test_source_clarification_does_not_count_as_restoring_a_metric():
    ratio = report.ratio_observation(report.ROOT)
    assert "5/13" in ratio and "4 次改回转述" in ratio and "1 次标为待核" in ratio
    assert "353 个周期中 46 个受限" in ratio
    alerts = report.alert_scope_observation(report.ROOT)
    assert "能解析 20 份" in alerts and "7 份提及" in alerts and "2 份把 Pod" in alerts


@pytest.mark.parametrize(
    "change",
    [
        {"proof": "e" * 64},
        {"first": "2"},
        {"precise": "0"},
        {"reason": "0"},
        {"self_refs": "0"},
        {"outcome": "qualified"},
        {"y": "LABA|LABA|LABA|LABA"},
    ],
)
def test_ratio_requires_same_drafts_first_citation_and_disposition(tmp_path, change):
    source = report.ROOT / "COMBINED_HANDOFF.csv"
    shutil.copyfile(source, tmp_path / source.name)
    _alter_reading(tmp_path, "HANDOFF_RATIO.csv", {"session": "07"}, change)
    with pytest.raises(ValueError):
        report.ratio_observation(tmp_path)


@pytest.mark.parametrize(
    "change",
    [{"fraction": "75/256"}, {"same_level": "1"}, {"owner": "s", "same_level": "1"}],
)
def test_alert_review_cannot_assign_a_pod_count_to_a_container(tmp_path, change):
    _alter_reading(
        tmp_path, "ALERT_PERCENT.csv", {"case": "FL05-r2", "block": "summary"}, change
    )
    with pytest.raises(ValueError):
        report.alert_scope_observation(tmp_path)


def test_member_coverage_and_real_single_container_preview_are_distinct():
    members = report.member_observation(report.ROOT)
    assert "0/16" in members and "14/16" in members and "16 项降至 2 项" in members
    assert "无法估算纠错率" in members
    live = report.preview_observation(report.ROOT)
    assert "15 个 Pod 全是单容器" in live and "11 个能算增量" in live
    assert "只有 2 个" in live and "1,644" in live


@pytest.mark.parametrize(
    "change",
    [
        {"arm": "A"},
        {"d1": "HL-N"},
        {"abstained": "0"},
        {"first": "1"},
        {"actual": "LL"},
        {"d3": "LL-N"},
        {"final": "L?-N"},
        {"third_resolved": "2"},
        {"small_upgrades": "1"},
    ],
)
def test_member_comparison_checks_action_and_abstention_at_every_stage(
    tmp_path, change
):
    source = report.ROOT / "CFS_PERIOD_REPLAY.json"
    shutil.copyfile(source, tmp_path / source.name)
    _alter_reading(tmp_path, "CFS_MEMBER_HANDOFF.csv", {"slot": "08"}, change)
    with pytest.raises(ValueError):
        report.member_observation(tmp_path)


@pytest.mark.parametrize(
    "before,after",
    [
        ("48、56、6", "50、56、6"),
        ("全部是单容器 Pod", "容器数未知"),
        ("4 条缺有效差分", "0 条缺有效差分"),
    ],
)
def test_preview_cannot_turn_stale_or_short_samples_into_confirmation(
    tmp_path, before, after
):
    source = report.ROOT / "HARNESS_TRANSFER.md"
    study = (
        source.read_text(encoding="utf8")
        .split("\n## 第一百一十四轮结果\n")[1]
        .split("\n## ")[0]
    )
    assert before in study
    (tmp_path / source.name).write_text(
        "\n## 第一百一十四轮结果\n" + study.replace(before, after), encoding="utf8"
    )
    with pytest.raises(ValueError):
        report.preview_observation(tmp_path)


def test_review_summary_separates_locating_classifying_and_editing():
    summary = report.review_observation(report.ROOT)
    assert "24 份 Holmes" in summary and "5/7" in summary
    assert "2 份终稿" in summary and "3 对" in summary and "2/3" in summary
    assert "原作者自纠" in summary and "局部冲突" in summary and "摘要" in summary
    assert all(f"{n:,}" in summary for n in (328653, 380165, 380892))
    assert "都多约 16%" in summary


def _review_fixture(folder, ledger, edit):
    for name in (
        "INTERFACE_CLAIMS",
        "INTERFACE_REVIEW",
        "CONTRARY_CLAIMS",
        "CONTRARY_REVIEW",
        "CONTRARY_EDIT",
    ):
        path = folder / f"{name}.csv"
        if name != ledger:
            shutil.copyfile(report.ROOT / path.name, path)
            continue
        with (report.ROOT / path.name).open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
        edit(rows)
        with path.open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(rows)


@pytest.mark.parametrize(
    ("ledger", "where", "change"),
    [
        ("INTERFACE_CLAIMS", {"terminal": "1"}, {"a_support": "only"}),
        ("INTERFACE_CLAIMS", {"terminal": "1"}, {"a_size": "45"}),
        ("INTERFACE_REVIEW", {"arm": "plain"}, {"read_stop": "7147"}),
        ("CONTRARY_CLAIMS", {"reference": "A"}, {"a_field": "explains"}),
        ("CONTRARY_REVIEW", {"index": "1"}, {"end": "70"}),
        ("CONTRARY_REVIEW", {"index": "2"}, {"label": "A"}),
        ("CONTRARY_REVIEW", {"index": "2"}, {"tokens": "18001"}),
        ("CONTRARY_EDIT", {"arm": "direct"}, {"screened": "0"}),
        ("CONTRARY_EDIT", {"arm": "direct"}, {"harm_a": "1"}),
        ("CONTRARY_EDIT", {"arm": "linked"}, {"reader_b": "FL"}),
        ("CONTRARY_EDIT", {"arm": "linked"}, {"changed_fields": "0.cause|1.cause"}),
    ],
)
def test_review_requires_same_pair_and_confirmed_fix(tmp_path, ledger, where, change):
    def alter(rows):
        row = next(
            r
            for r in rows
            if r["run"] == "FL04-r2" and all(r[k] == v for k, v in where.items())
        )
        row.update(change)

    _review_fixture(tmp_path, ledger, alter)
    with pytest.raises(ValueError):
        report.review_observation(tmp_path)


def test_screening_cost_counted_once_per_report_only_in_screened_arms(tmp_path):
    def alter(rows):
        for r in rows:
            if r["run"] == "FL04-r2":
                r["tokens"] = str(int(r["tokens"]) + 100)

    _review_fixture(tmp_path, "CONTRARY_REVIEW", alter)
    summary = report.review_observation(tmp_path)
    assert all(f"{n:,}" in summary for n in (328653, 380265, 380992))


def test_cluster_summary_needs_both_probe_and_client_evidence(tmp_path):
    path = tmp_path / "CART_LIVENESS.json"
    for key in ("calls", "samples"):
        data = json.loads((report.ROOT / path.name).read_text(encoding="utf8"))
        if key == "calls":
            data[key][72]["reads"] = 0
        else:
            data[key][1]["ordinary_ok"] = False
        path.write_text(json.dumps(data), encoding="utf8")
        with pytest.raises(ValueError):
            report.cluster_observation(tmp_path)


def test_corrupted_duplicate_cannot_silently_inflate_a_score(tmp_path):
    path = tmp_path / "HARNESS_ABLATION.csv"
    shutil.copyfile(report.ROOT / path.name, path)
    rows = path.read_text(encoding="utf8").splitlines()
    rows[1] = rows[2]
    path.write_text("\n".join(rows), encoding="utf8")
    with pytest.raises(ValueError, match="identity"):
        report.load(tmp_path, "HARNESS_ABLATION", ("case", "rep"), 6)


def test_nested_times_need_an_independent_wait_marker(tmp_path):
    source = report.ROOT / "NESTED_PROBE.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    dest = tmp_path / source.name
    dest.write_text(json.dumps(data), encoding="utf-8")
    summary = report.recommendation_observation(tmp_path)
    assert "32/32" in summary and "241.6" in summary
    data["batch"]["data"][5]["marks"].clear()
    dest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        report.recommendation_observation(tmp_path)


def test_cart_checkpoint_checks_timing_agreement(tmp_path):
    for filename in (
        "PAIRED_CART_PRIORITY.json",
        "CART_PRIORITY_TRIAL.json",
        "CART_TRACE_TRIAL.json",
    ):
        shutil.copyfile(report.ROOT / filename, tmp_path / filename)
    assert "18/30" in report.cart_priority(tmp_path)
    ledger = tmp_path / "CART_TRACE_TRIAL.json"
    data = json.loads(ledger.read_text(encoding="utf8"))
    data[0]["rows"][1][2][-2] = 400_000_000
    ledger.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="recheck client"):
        report.cart_priority(tmp_path)


def test_recovery_checkpoint_requires_intact_comparisons(tmp_path):
    for filename in ("CART_TRACE_HANDOFF.csv", "RECOVERY_ROUTES.json"):
        shutil.copyfile(report.ROOT / filename, tmp_path / filename)
    summary = report.recovery_observation(tmp_path)
    assert "20 个会话" in summary and "1/3" in summary and "2/3" in summary
    ledger = tmp_path / "RECOVERY_ROUTES.json"
    data = json.loads(ledger.read_text(encoding="utf8"))
    data["two_lines"]["main"]["preselect"]["current_retained"] = True
    ledger.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="two-line"):
        report.recovery_observation(tmp_path)


@pytest.mark.parametrize(
    ("field", "value"), [("choice", "native"), ("first", "YY"), ("review", "??")]
)
def test_restart_checkpoint_checks_selection_and_review(tmp_path, field, value):
    path = tmp_path / "RESTART_SELFCHECK.json"
    shutil.copyfile(report.ROOT / path.name, path)
    summary = report.restart_observation(tmp_path)
    assert "8 个双容器 Pod" in summary and "各 16/16" in summary
    assert "32 张减至 16 张" in summary
    rows = json.loads(path.read_text(encoding="utf8"))
    row = next(r for r in rows if r["start"] == "first")
    row[field] = value
    path.write_text(json.dumps(rows), encoding="utf8")
    with pytest.raises(ValueError, match="restart handoffs"):
        report.restart_observation(tmp_path)


@pytest.mark.parametrize("fault", ["probe", "link", "marker"])
def test_catalog_checkpoint_requires_paired_and_independent_clocks(tmp_path, fault):
    path = tmp_path / "CATALOG_BOUNDARY.json"
    shutil.copyfile(report.ROOT / path.name, path)
    summary = report.catalog_observation(tmp_path)
    assert "36 次健康检查" in summary and "42/72" in summary and "72/72" in summary
    data = json.loads(path.read_text(encoding="utf8"))
    group = next(g for g in data["groups"] if g["mode"] == "relay")
    method = "Check" if fault == "probe" else "ListProducts"
    row = next(r for r in group["rows"] if r["group"] and r["method"] == method)
    if fault == "probe":
        row["elapsed"] = 80_000_000
    elif fault == "link":
        row["spans"][0]["parent"] += 1
    else:
        row["post"] = 0
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="catalog timing"):
        report.catalog_observation(tmp_path)


def test_reread_and_witness_summaries():
    reread = report.reread_observation(report.ROOT)
    assert "458–488" in reread and "80–82" in reread and "唯一的 5xx" in reread
    witness = report.witness_observation(report.ROOT)
    assert "24 份" in witness and "11 份" in witness
    assert "3 份看不出冲突" in witness and "另 2 份" in witness
    assert "25 页" in witness and "18 页" in witness


@pytest.mark.parametrize(
    "fault", ["missing", "repeat", "changed", "loss", "error", "cap"]
)
def test_reread_requires_matching_fixed_windows(tmp_path, fault):
    path = tmp_path / "FRONTEND_REREAD.json"
    data = json.loads((report.ROOT / path.name).read_text(encoding="utf8"))
    first = data[0]
    if fault == "missing":
        data.pop()
    elif fault == "repeat":
        data[2] = first
    elif fault == "changed":
        first["reference"][0] += 1
    elif fault == "loss":
        first["fixed"]["counts"]["all"] = [first["reference"][0] - 1, 1, 0]
    elif fault == "error":
        first["fixed100"]["counts"]["errors"] = [1, 0, 0]
    else:
        first["fixed100"]["counts"]["all"] = [101, first["reference"][0] - 101, 0]
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        report.reread_observation(tmp_path)


@pytest.mark.parametrize(
    "fault", ["cohort", "rejected", "latest", "duplicate", "weaker", "outside"]
)
def test_monitor_needs_a_witness_for_the_full_lower_bound(tmp_path, fault):
    path = tmp_path / "MONITOR_WITNESSES.json"
    data = json.loads((report.ROOT / path.name).read_text(encoding="utf8"))
    row = data["FL10-r1"]
    if fault == "cohort":
        data["other"] = data.pop("FL02-r2")
    elif fault == "rejected":
        row["rejected"] = [1]
    elif fault == "latest":
        row["latest_bound"] = row["minimum"]
    elif fault == "duplicate":
        row["references"].append(row["references"][0])
    elif fault == "weaker":
        row["preserved"] = row["any_positive"]
    else:
        row["preserved"]["smallest"] = [[999]]
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        report.witness_observation(tmp_path)


def test_request_lookup_counts_each_replayed_request_once():
    claims = report.load(report.ROOT, "LOG_SOURCE_CLAIMS", ("case",), 24)
    summary = report.request_lookup_observation(report.ROOT, claims)
    assert (
        "300 笔成功请求" in summary
        and "298 笔回复" in summary
        and "补回 2 笔" in summary
    )
    assert "24 份实际学习轨迹" in summary and "546 次日志查询有 253 次" in summary
    assert "150 次命中多于显示" in summary and "127 次受时间筛选影响" in summary
    assert "4 次中，只有 1 次" in summary and "下一轮放宽时间窗" in summary


@pytest.mark.parametrize(
    ("ledger", "where", "change"),
    [
        ("CAUSAL_LOG_REPLAY", {"request": "63", "order": "server"}, {"A_view": "103"}),
        ("REQUEST_LOOKUP_DEMAND", {"case": "FL07-r2"}, {"calls": "56"}),
        ("REQUEST_LOOKUP_DEMAND", {"case": "FL07-r2"}, {"gap": "19"}),
        ("REQUEST_LOOKUP_DEMAND", {"case": "FL07-r2"}, {"prior_complete": "1"}),
        ("REQUEST_LOOKUP_DEMAND", {"case": "FL07-r2"}, {"time_request": "0"}),
        ("REQUEST_LOOKUP_DEMAND", {"case": "FL07-r1"}, {"time_request": "1"}),
    ],
)
def test_lookup_checks_both_merge_orders_and_documented_retry(
    tmp_path, ledger, where, change
):
    claims = report.load(report.ROOT, "LOG_SOURCE_CLAIMS", ("case",), 24)
    for name in (
        "CAUSAL_LOG.json",
        "CAUSAL_LOG_REPLAY.csv",
        "REQUEST_LOOKUP_DEMAND.csv",
    ):
        shutil.copyfile(report.ROOT / name, tmp_path / name)
    path = tmp_path / f"{ledger}.csv"
    with path.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    row = next(r for r in rows if where.items() <= r.items())
    row.update(change)
    with path.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError):
        report.request_lookup_observation(tmp_path, claims)


def test_real_log_counts_and_staged_completion_are_separate():
    actual = report.filter_observation(report.ROOT)
    assert "1,415 笔" in actual and "1,675 行" in actual and "多算 260 行" in actual
    assert "149 行" in actual and "111 行" in actual
    staged = report.count_handoff_observation(report.ROOT)
    assert "各 6/6 正确" in staged and "12/12 填全" in staged
    assert "纠错率分母为零" in staged


@pytest.mark.parametrize(
    "fault", ["repeat", "boundary", "offset", "method", "nonuser", "population"]
)
def test_filter_counts_check_attribution_per_window(tmp_path, fault):
    path = tmp_path / "FRONTEND_FILTERS.json"
    windows = json.loads((report.ROOT / path.name).read_text(encoding="utf8"))
    row = windows[0]
    after = row["modes"]["after"]
    if fault == "repeat":
        windows[-1] = row
    elif fault == "boundary":
        row["boundary"]["limited"] = 1
    elif fault == "offset":
        # Same net overcount, but a missed request and an extra hit.
        after["missed"] += 1
        after["extra"] += 1
        after["causes"]["nonuser"] += 1
    elif fault == "method":
        after["causes"]["method"] -= 1
        after["causes"]["nonuser"] += 1
    elif fault == "nonuser":
        row["modes"]["after_get"]["causes"] = {"outside": 37}
    else:
        row["routes"]["POST /cart"][0] -= 1
        row["routes"]["GET /cart"][0] += 1
    path.write_text(json.dumps(windows), encoding="utf8")
    with pytest.raises(ValueError):
        report.filter_observation(tmp_path)


@pytest.mark.parametrize(
    "fault", ["duplicate", "arm", "certain", "guess", "omission", "alarm", "final"]
)
def test_handoff_requires_matching_evidence_at_each_stage(tmp_path, fault):
    data = tmp_path / "CART_HANDOFF_WINDOWS.json"
    windows = json.loads((report.ROOT / data.name).read_text(encoding="utf8"))
    ledger = tmp_path / "CART_COUNT_HANDOFF.csv"
    with (report.ROOT / ledger.name).open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    row = next(r for r in rows if r["provided"] == "add")
    if fault == "duplicate":
        rows[-1]["event_sha256"] = rows[0]["event_sha256"]
    elif fault == "arm":
        row["review"] = "plain" if row["review"] == "scope" else "scope"
    elif fault == "certain":
        # With all other counts saturated, the unknown is now deducible.
        window = windows[int(row["window"]) - 1]
        window["users"] = window["after"].copy()
        window["users"][2] -= window["users"][4]
    elif fault == "guess":
        row["view_1"] = row["view_final"]
    elif fault == "omission":
        row["add_2"] = "-1"
    elif fault == "alarm":
        row["first"] = "2"
    else:
        row["view_final"] = "-1"
    data.write_text(json.dumps(windows), encoding="utf8")
    with ledger.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError):
        report.count_handoff_observation(tmp_path)


def test_multi_error_summary_requires_the_same_cited_calls(tmp_path):
    text = report.multi_error_observation(report.ROOT)
    assert "0/2" in text and "1/2" in text and "48%" in text
    file = tmp_path / "HANDOFF_MULTI_REVIEW.json"
    data = json.loads((report.ROOT / file.name).read_text(encoding="utf8"))
    case = data["FL04-r2"]["sessions"]
    case["np"]["n"] = case["n"]["n"]
    file.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        report.multi_error_observation(tmp_path)


def test_probe_comparison_is_about_review_order():
    text = report.checkout_probe_observation(report.ROOT)
    assert "312 笔模拟订单" in text and "14/18" in text and "18/18" in text
    assert "10 次注入" in text and "未测 Agent 整题得分" in text


@pytest.mark.parametrize("target", ["missing", "extra", "clocks", "late", "restarted"])
def test_probe_summary_needs_both_nested_and_full_data(tmp_path, target):
    main = tmp_path / "CHECKOUT_CLOCK_TRIAL.json"
    side = tmp_path / "CHECKOUT_PROBE_WINDOWS.json"
    data = json.loads((report.ROOT / main.name).read_text(encoding="utf8"))
    pages = json.loads((report.ROOT / side.name).read_text(encoding="utf8"))
    if target == "missing":
        pages[0]["pages"][1] = {"miss": "inactive"}
    elif target == "extra":
        pages[1]["pages"].append(pages[1]["pages"][0])
    elif target == "clocks":
        data["windows"][0]["clocks"][2][3] += 1
    elif target == "late":
        pages[0]["pages"][0]["lag"] = 2
    elif target == "restarted":
        data["windows"][0]["after"]["values"]["A"]["epoch"] = "other"
    main.write_text(json.dumps(data), encoding="utf8")
    side.write_text(json.dumps(pages), encoding="utf8")
    with pytest.raises(ValueError):
        report.checkout_probe_observation(tmp_path)
