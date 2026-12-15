"""Archive replay and session grading with small synthetic tasks only."""

from copy import deepcopy

import pytest
from test_http_partial import ORDER, VIEW, batch
from test_journey_trace import fixture

from experiments.business import journey_trace as jt
from experiments.business import partial_trial
from triage.http_recovery import investigate


def _archive():
    tasks, spans, receipts, frontend = batch(ORDER, VIEW, VIEW)
    return tasks, {"spans": spans, "receipts": receipts, "frontend": frontend}


@pytest.mark.parametrize("source", ["frontend", "receipts", "spans"])
@pytest.mark.parametrize("index", range(6))
def test_one_read_from_incomplete_evidence(source, index):
    tasks, pages = _archive()
    span, receipt, _ = pages["frontend"][index]
    altered = partial_trial._drop(pages, span, receipt, [source])
    before = investigate(tasks, **altered)
    owner = 1 if index < 4 else index - 2
    assert before.state == "partial" and before.gaps == ((owner, source),)
    assert before.next_source == source and not before.observations
    calls = []

    def fetch(name):
        calls.append(name)
        data = pages[name]
        return data if name == "receipts" else data[::-1]

    result = investigate(tasks, **altered, reread=fetch)
    assert result.state == "aligned" and result.read == source and calls == [source]
    assert result.observations == investigate(tasks, **pages).observations
    assert not result.gaps and result.next_source is None
    assert result.observations[0][1].failure == "redirect_get"
    assert not any(k in repr(result) for k in (receipt, span, "trace_id", "session", "parent_span_id"))


def test_recheck_is_for_a_single_static_page_even_with_multiple_gaps():
    tasks, pages = _archive()
    first = deepcopy(pages)
    first["frontend"].pop(0)
    first["spans"] = first["spans"][:-2]
    before = investigate(tasks, **first)
    assert before.next_source == "spans"
    assert before.gaps == ((1, "frontend"), (2, "spans"), (3, "spans"))
    after = investigate(tasks, **first, reread=pages.__getitem__)
    assert after.read == "spans" and not after.next_source
    assert after.gaps == ((1, "frontend"),) and not after.observations


def test_a_complete_or_contradictory_batch_does_not_spend_a_query():
    tasks, pages = _archive()

    def fail(name):
        pytest.fail(name)

    assert investigate(tasks, **pages, reread=fail).state == "aligned"
    pages["spans"][1]["parent_span_id"] = pages["spans"][-1]["parent_span_id"]
    assert investigate(tasks, **pages, reread=fail).state == "hold"
    pages["receipts"].pop()
    assert investigate(tasks, **pages, reread=fail).state == "hold"


@pytest.mark.parametrize("behavior", ["same", "none", "io", "replace", "discard", "extra"])
def test_a_missed_archive_or_replaced_page_cannot_yield_a_result(behavior):
    tasks, pages = _archive()
    visible = deepcopy(pages)
    visible["spans"].pop(0)

    def read(name):
        if behavior == "io":
            raise OSError("unavailable")
        if behavior == "none":
            return None
        if behavior == "same":
            return visible[name]
        after = deepcopy(pages[name])
        if behavior == "replace":
            # Still a legal path by itself. Existing rows must remain intact,
            # even if the callback changes its own copy of the old evidence.
            after[-1]["duration_ns"] += 1
            visible[name][-1]["duration_ns"] += 1
        if behavior == "discard":
            after.pop()
        if behavior == "extra":
            after.append(deepcopy(after[-1]))
        return after

    outcome = investigate(tasks, **visible, reread=read)
    assert outcome.read == "spans" and not outcome.next_source and not outcome.observations
    assert outcome.state == ("partial" if behavior in ("same", "none", "io") else "hold")


def test_complementary_swaps_and_one_loss_cannot_trigger_early_release():
    tasks, pages = _archive()
    spans = pages["spans"]
    receipts = pages["receipts"]
    for field in ("trace_id", "parent_span_id"):
        spans[2][field], spans[4][field] = spans[4][field], spans[2][field]
    receipts[0][1][1], receipts[1][0][0] = receipts[1][0][0], receipts[0][1][1]
    assert investigate(tasks, **pages).state == "hold"
    hidden = {**pages, "spans": spans[:4] + spans[5:]}
    # The omission hides exactly the chronology that exposed the swap.
    proposal = investigate(tasks, **hidden)
    assert proposal.state == "partial" and proposal.next_source == "spans"
    assert proposal.gaps == ((1, "spans"),) and proposal.observations == ()
    result = investigate(tasks, **hidden, reread=pages.__getitem__)
    assert result.state == "hold" and result.observations == ()


def test_all_mutations_compared_to_untouched_independent_sessions():
    raw, spans, logs = fixture(ORDER, VIEW, VIEW)
    rs = jt.Responses(raw, logs)
    tasks = [r["requests"] for r in raw]
    clean = (tasks, spans, rs.receipts, rs.references, jt._truth(logs))
    saved = deepcopy(clean)
    report = partial_trial.evaluate(*clean)
    assert saved == clean
    for channel in ("spans", "receipts", "frontend"):
        case = report["loss"][channel]
        assert case["recovered_batches"] == case["refetches"] == case["cases"] == 6
        assert case["rows_reread"] == 36 and case["correct"] == 12
        assert (
            case["strict_batches"]
            == case["also_pass_with_same_incomplete_copy"]
            == case["premature_reports"]
            == 0
        )
    swaps = report["swaps"]
    assert swaps["both_different"]["wrong_when_strict_stopped"] == 2
    assert swaps["both_different"]["new_wrong_after_gate"] == 0
    assert swaps["mixed_different"]["new_wrong_if_reported_early"] == 2
    assert (
        swaps["mixed_different"]["early_reports"] == swaps["mixed_different"]["new_batches_after_replay"] == 0
    )
    # Both views have the same method and timestamp. Two coordinated swaps
    # will evade these checks even in a complete batch. Preserve the limit.
    assert swaps["both_same"]["wrong_after_gate"] == 2
    assert swaps["mixed_same"]["same_swaps_batches"] == 2
    assert swaps["mixed_same"]["intact_archive_batches"] == 0
    assert all(x not in repr(report) for x in (spans[0]["span_id"], rs.receipts[0][0][0]))


def test_zero_counts_survive_export_when_all_same_origin_swaps_pass():
    raw, spans, logs = fixture(ORDER, VIEW, VIEW)
    rs = jt.Responses(raw, logs)
    report = partial_trial.evaluate(
        [c["requests"] for c in raw], spans, rs.receipts, rs.references, jt._truth(logs)
    )
    swaps = report["swaps"]
    assert swaps["mixed_same"]["new_batches_after_replay"] == 0
    assert swaps["both_same"]["wrong_when_strict_stopped"] == 0
    assert swaps["mixed_different"].keys() == swaps["mixed_same"].keys()
    assert swaps["both_same"].keys() == swaps["spans_different"].keys()
    assert report["loss"]["spans+receipts"]["refetches"] == 0
    assert report["loss"]["spans"].keys() == report["loss"]["spans+frontend"].keys()
