"""Compare the final report to independent Go expectations, including the actual counterexample facts."""

from copy import deepcopy
from dataclasses import replace

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_report_progress_trial as trial

logs = harness.logs


def test_later_witness_replaces_earlier_draft_evidence_without_additional_review_reads(logs):
    groups = panels()
    before = deepcopy(groups)
    result = trial.measure(harness.boundary()[0], logs, groups)
    assert before == groups
    assert result["dispatches"] == {"frontend": 18, "probes": 52}
    assert (
        result["formats"]["plain"]
        == result["formats"]["grouped"]
        == {
            "pages": 9,
            "probes": 26,
            "checked": 134,
            "confirmed": 24,
            "corrected": 21,
            "drafts": 6,
            "early_counterexamples": 12,
            "changed_count": 12,
            "moved_citation": 12,
        }
    )
    for text in ("example-", "Unimplemented", "paymentservice", "GET /cart"):
        assert text not in repr(result)


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize(
    "mode", ["unrelated", "fact", "prefix", "position", "calls", "missing", "denominator", "count", "order"]
)
def test_even_a_locally_consistent_wrong_preview_is_detected(logs, grouped, mode):
    group = panels()[-1]
    session = trial.quote_capture._Panel(harness.boundary()[0], logs, group, grouped=grouped)
    claims = tuple(trial.quote_statement.CLAIMS)
    sample = trial._freeze(session, claims, grouped)
    block, early, final, draft, positions = sample
    rows = group["observations"]
    stats = trial._score(rows, claims, sample)
    assert stats["corrected"] == 5 and stats["moved_citation"] == 4
    checks = list(final.checks)
    check = checks[2]
    if mode == "unrelated":
        draft["explanation"] = "extra"
    if mode in ("fact", "prefix"):
        text = (
            early.checks[2].replacement
            if mode == "prefix"
            else check.replacement.replace("paymentservice", "shippingservice")
        )
        assert text != check.replacement
        checks[2] = replace(check, replacement=text)
        draft["root_causes"][0]["evidence"][3] = text
    if mode == "position":
        positions[1] = positions[0]
    if mode == "calls":
        final = replace(final, calls=final.calls + 1)
    if mode == "missing":
        draft = None
    if mode == "denominator":
        checks[2] = replace(check, total=10)
    if mode == "count":
        checks[2] = replace(check, refuted=1)
    if mode == "order":
        checks.reverse()
    final = replace(final, checks=tuple(checks))
    with pytest.raises(ValueError):
        trial._score(rows, claims, (block, early, final, draft, positions))
