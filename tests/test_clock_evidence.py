"""Synthetic, visible Holmes pages only. Matching a clock does not identify an RPC."""

import copy
import json

import pytest
from test_currency_timing import (
    EPOCH_MS,
    FRONT,
    HOME_CLAIM,
    HOME_ID,
    LIST,
    MONEY,
    ORDER,
    currency,
    example,
    logs,
    stamp,
    visible,
)
from test_log_coverage import page, record
from test_recommendation_match import A, _list

from triage import clock_evidence
from triage.trajectory import review


def inspect(raw):
    return clock_evidence.inspect(raw, review(raw))


def matches(citation):
    assert citation["count"] == len(citation["matches"])
    return sorted(
        (m["service"], m["call"], m["line"], m["visible_from"], m["delta_ns"]) for m in citation["matches"]
    )


def test_clock_citations_use_each_printed_precision_and_redact_input():
    raw = example()
    trace = review(raw)
    before = copy.deepcopy((raw, trace))
    note = clock_evidence.inspect(raw, trace)
    citations = note["citations"]
    assert all(c["claim"] == "root_causes.0" for c in citations)
    assert [(c["field"], c["ordinal"]) for c in citations] == [
        *(("evidence.0", i) for i in range(1, 4)),
        *(("evidence.1", i) for i in range(1, 5)),
    ]
    assert [c["precision_ns"] for c in citations[:3]] == [1000, 1_000_000, 100_000]
    assert matches(citations[0]) == [(FRONT, 1, 5, 2, 0)]
    assert matches(citations[1]) == []  # .319 is one full millisecond away; .320 in another second.
    assert matches(citations[5]) == [(ORDER, 2, 1, 2, 0), (FRONT, 1, 2, 2, -800_000)]
    text = clock_evidence.markdown(note)
    assert text.strip() and (raw, trace) == before
    for secret in (
        HOME_CLAIM,
        HOME_ID[:8],
        "private",
        "internal-call",
        "03:04:",
        "2027-02",
        str(EPOCH_MS)[:10],
    ):
        assert secret not in text + json.dumps(note, ensure_ascii=False)


def test_any_wording_but_only_full_clocks_in_evidence_strings():
    raw = example(home="24:00:00.000 03:04:05.32 03:04:05.3200000001 .320", order="")
    assert inspect(raw) is None
    report = json.loads(raw["result"])
    report["root_causes"][0]["cause"] = "03:04:05.320"
    report["root_causes"].append(
        {"object": FRONT, "evidence": [{"clock": "03:04:05.320"}, "observed at 03:04:05.320!"]}
    )
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report)
    (entry,) = inspect(raw)["citations"]
    assert (entry["claim"], entry["field"], entry["ordinal"]) == ("root_causes.1", "evidence.1", 1)
    assert matches(entry) == [(MONEY, 3, 4, 2, 0)]


def test_nearest_day_utc_offsets_and_strict_one_unit_boundary():
    stamps = [
        "2027-02-03T23:59:59.999000000Z",
        "2027-02-03T23:59:59.999000001Z",
        "2027-02-04T08:00:00.000999999+08:00",
        "2027-02-04T08:00:00.001000000+08:00",
    ]
    rows = [json.dumps(dict(logs()[ORDER][0], timestamp=t)) for t in stamps]
    extra = page(*rows, pod_name=f"{ORDER}-private-pod", start_time=stamps[0], end_time=stamps[-1])
    (entry,) = inspect(example(home="00:00:00.000", order="", extra=[extra]))["citations"]
    assert matches(entry) == [(ORDER, 4, 2, 2, -999_999), (ORDER, 4, 3, 2, 999_999)]


def test_explicit_date_cannot_wrap_to_the_same_clock_on_another_day():
    quoted = "2027-02-03T11:04:05.320+08:00 vs 2027-02-04T11:04:05.320+08:00"
    first, second = inspect(example(home=quoted, order=""))["citations"]
    assert matches(first) == [(MONEY, 3, 4, 2, 0)]
    assert matches(second) == []


def test_decimal_epoch_seconds_preserve_adjacent_nanoseconds():
    rows = [_list(f"{EPOCH_MS // 1000}.32000000{i}", A) for i in range(3)]
    extra = page(
        *rows, pod_name="recommendationservice-private-pod", start_time=stamp(0), end_time=stamp(500)
    )
    (entry,) = inspect(example(home="03:04:05.320000001", order="", extra=[extra]))["citations"]
    assert entry["precision_ns"] == 1
    assert matches(entry) == [("recommendationservice", 4, 2, 2, 0)]


def test_repeated_lines_use_maximum_multiplicity_and_earliest_visible_occurrence_per_pod():
    a = logs()[ORDER][1]
    b = {**a, "message": "another entry"}
    other = page(json.dumps(a), pod_name=f"{ORDER}-another-pod", start_time=stamp(0), end_time=stamp(500))
    raw = record([visible(ORDER, [a])], [visible(ORDER, [a, a, b])], [visible(ORDER, [b, a, a]), other])
    raw["result"] = raw["messages"][-1]["content"] = example(home="03:04:05.317", order="")["result"]
    raw["tool_calls"].reverse()  # Call numbers differ from both visibility and reply order.
    (entry,) = inspect(raw)["citations"]
    assert matches(entry) == [
        (ORDER, 1, 1, 4, 0),
        (ORDER, 3, 2, 3, 0),
        (ORDER, 3, 3, 3, 0),
        (ORDER, 4, 1, 2, 0),
    ]


def test_report_binds_both_orders_before_showing_the_same_witness():
    row = logs()[ORDER][1]
    a, b = visible(ORDER, [row]), visible(ORDER, [row, row])
    raw = record([a, b], [a])
    raw["tool_calls"].reverse()
    raw["result"] = raw["messages"][-1]["content"] = example(home="ShipOrder 03:04:05.317", order="")[
        "result"
    ]
    original = copy.deepcopy(raw)
    note = inspect(raw)
    assert raw == original
    assert [(p["call"], p["issued"]) for p in note["pages"]] == [(1, 3), (2, 2), (3, 1)]
    # Archive #2 still wins the tie and points to the correct request.
    assert [(p["call"], p["issued"], p["line"]) for p in note["citations"][0]["matches"]] == [
        (2, 2, 1),
        (2, 2, 2),
    ]
    raw["tool_calls"] = [raw["tool_calls"][1], raw["tool_calls"][2], raw["tool_calls"][0]]
    note = inspect(raw)
    assert "归档 #1（发出 #2） 第2行" in clock_evidence.markdown(note)
    assert "归档 #1（发出 #2） 第2行" in clock_evidence.batch({"case": ("ticket", note)})
    assert "internal-call" not in json.dumps(note)


def test_only_visible_validated_pages_supply_candidates():
    raw = example(home="03:04:06.320", order="")
    tool = raw["tool_calls"][2]
    tool["result"]["data"] = visible(MONEY, [currency(1320, LIST)])[1]
    assert matches(inspect(raw)["citations"][0]) == []
    for problem in ("error", "footer"):
        changed = example(home="03:04:05.320", order="")
        if problem == "error":
            changed["tool_calls"][2]["result"]["error"] = "partial"
        else:
            reply = next(m for m in changed["messages"] if m.get("tool_call_id") == tool["tool_call_id"])
            reply["content"] = reply["content"].replace("- Namespace: boutique", "- Namespace: elsewhere")
        assert matches(inspect(changed)["citations"][0]) == []


@pytest.mark.parametrize("field", ["target", "visible_from", "call"])
def test_stale_trace_is_not_citable(field):
    raw = example()
    trace = review(raw)
    trace["events"][0][field] += 1
    assert clock_evidence.inspect(raw, trace) is None


def _multi(prefix, declaration="- Container(s): Multiple containers"):
    line = json.dumps(logs()[ORDER][0])
    args, body = visible(ORDER, [logs()[ORDER][0]])
    mixed = body.replace(line, prefix + line).replace("Display:", declaration + "\nDisplay:")
    return example(home="03:04:05.101000000", order="", extra=[(args, mixed)])


def test_mixed_container_lines_need_an_exact_source_and_are_always_separate():
    raw = _multi("checkoutservice-private-pod/server: ")
    # Remove the primary hit without changing the multi-container copy.
    reply = next(m for m in raw["messages"] if m.get("tool_call_id") == "internal-call-1")
    reply["content"] = reply["content"].replace(stamp(101), stamp(110))
    note = inspect(raw)
    (c,) = note["citations"]
    assert not c["matches"] and c["mixed_count"] == 1
    assert c["mixed"][0]["call"] == 4
    assert "多容器" in clock_evidence.markdown(note)
    for change in ("", "wrong-pod/server: ", "checkoutservice-private-pod/sidecar: "):
        reply = next(m for m in raw["messages"] if m.get("tool_call_id") == "internal-call-3")
        orig = reply["content"]
        reply["content"] = orig.replace("checkoutservice-private-pod/server: ", change)
        assert inspect(raw)["citations"][0]["mixed_count"] == 0
        reply["content"] = orig
    reply["content"] = orig.replace("Display:", "- Container: server\nDisplay:")
    assert inspect(raw)["citations"][0]["mixed_count"] == 0


def test_quoted_event_can_disagree_with_the_exact_time_despite_a_nearby_match():
    rows = logs()
    rows[MONEY].append(currency(1320))
    rows[MONEY].append(currency(1322, LIST))
    note = inspect(example(rows))
    c = note["citations"][1]
    assert c["count"] == 1 and not c["term_hits"]
    assert c["matches"][0]["kind"] == "converted"
    assert [(r["kind"], r["delta_ns"]) for r in c["near"]] == [
        ("converted", -1_000_000),
        ("list_currencies", 2_000_000),
    ]
    assert "事件类型都不同" in clock_evidence.markdown(note)
    rows[MONEY][-2] = currency(1320, LIST)
    assert inspect(example(rows))["citations"][1]["term_hits"] == 1


def test_repeated_fraction_in_another_second_is_not_a_match_or_a_replacement():
    c = inspect(example())["citations"][1]
    assert c["count"] == 0
    assert [(r["line"], r["delta_ns"]) for r in c["shifted"]] == [(4, -1_000_000_000)]


def test_window_edge_excludes_only_those_lines_not_supported_by_the_query():
    args, text = visible(ORDER, [dict(logs()[ORDER][0], timestamp=stamp(t)) for t in (70, 90)])
    args["start_time"] = stamp(80)
    raw = example(home="03:04:05.070, 03:04:05.090", order="", extra=[(args, text)])
    note = inspect(raw)
    first, second = note["citations"]
    assert not first["matches"]
    assert matches(second) == [(ORDER, 4, 2, 2, 0)]
    assert note["pages"][-1]["outside"] == 1
    assert "归档 #4（发出 #4） 跳过 1 行" in clock_evidence.markdown(note)


def test_bad_clock_or_conflicting_pod_does_not_contribute():
    for wrong in ({"time": EPOCH_MS + 101}, {"pod": "another"}, {"container_name": "sidecar"}):
        rows = logs()
        rows[ORDER][0].update(wrong)
        c = inspect(example(rows, home="03:04:05.101000000", order=""))["citations"][0]
        assert not c["matches"]


def test_budget_refuses_instead_of_sampling_citations():
    assert inspect(example(home="03:04:05.101 " * 129, order="")) is None


def test_relaxed_window_can_mix_services_and_output_is_local_only(tmp_path):
    from scripts.trajectory_review import prepare

    raw = example(home="03:04:05.101", order="")
    c = inspect(raw)["citations"][0]
    assert c["sensitivity"] == {
        "0.5": {"lines": 1, "services": 1},
        "1": {"lines": 2, "services": 2},
        "2": {"lines": 3, "services": 2},
        "5": {"lines": 4, "services": 3},
    }
    source = tmp_path / "trace.json"
    batch = tmp_path / "review"
    source.write_text(json.dumps(raw), encoding="utf8")
    assert prepare(source, batch)["clocks_notes"] == 1
    text = (batch / "local/clocks.md").read_text("utf8")
    assert "| 1 | 1 | 0 | 1 | 1 |" in text
    packet = json.loads(next((batch / "packets").glob("*.json")).read_bytes())
    assert packet["trace"] == review(raw)
    assert not {"pages", "citations", "clocks"} & packet.keys()
    assert "03:04:" not in text + str(packet)


@pytest.mark.parametrize("suffix", ["+15:00", "-00:00", "+05:60"])
def test_invalid_explicit_clock_offset_is_not_ignored(suffix):
    assert not inspect(example(home="03:04:05.101" + suffix, order=""))
