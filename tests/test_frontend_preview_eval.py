"""Verify edit eligibility, counts and visibility without any recorded tool results or tokenizer."""

import json
from copy import deepcopy

import pytest
from test_frontend_preview import PARAMS, _complete, _error, _filler, _render

from scripts import frontend_preview_eval as audit

FOOTER = "\n\nfixture metadata Ω"
HEADER = "fixture header\n"


def fixture(conflict=False):
    rows = _filler()
    rows[0] = _error("same")
    rows[-1] = _complete("same", 500, 5)
    if conflict:
        rows[30] = _complete("same", session="other")
    rows[31] = _complete("slow", elapsed=185)
    return _render(rows)


def compare(body, *, mode="details", cost=len, available=True, bad_suffix=False):
    return audit.compare(
        HEADER + body + FOOTER + ("bad" if bad_suffix else ""),
        body,
        FOOTER,
        PARAMS,
        7,
        2,
        mode,
        cost,
        editable=available,
    )


@pytest.mark.parametrize("conflict", [True, False])
def test_guarded_can_lose_slow_evidence_or_add_a_pair(conflict):
    body = fixture(conflict)
    old = compare(body, mode="guarded")
    new = compare(body)
    assert old["omitted_slow"] == 1 and new["omitted_slow"] == 0
    assert old["added_errors"] == old["added_pairs"] == int(conflict)
    assert new["errors"] == new["paired"] == int(not conflict)
    assert new["added_errors"] == new["added_pairs"] == new["lost_errors"] == new["lost_pairs"] == 0
    assert new["over_target"] == new["shortened"] == 1


def test_measure_the_full_rendered_message_with_numbering_header_and_metadata():
    calls = []

    def length(text):
        calls.append(text)
        return len(text.encode())

    body = fixture()
    measured = compare(body, cost=length)
    message, preview = calls
    assert message == HEADER + body + FOOTER
    assert preview.startswith(HEADER + "[sample") and preview.endswith(FOOTER)
    assert measured["before"] == len(message.encode())
    assert measured["carried"] == 7 * len(message.encode())
    assert measured["removed"] == len(message.encode()) - len(preview.encode()) > 0
    assert measured["carried_removed"] == 7 * measured["removed"]


@pytest.mark.parametrize("growth", [0, 1, 100])
def test_no_saving_in_requested_unit_leaves_original_evidence(growth):
    report = compare(fixture(True), mode="guarded", cost=lambda s: 1 + growth * int("[sample" in s))
    assert report["reverted"] == 1 and report["shortened"] == report["removed"] == 0
    assert report["added_errors"] == report["added_pairs"] == report["omitted_slow"] == 0


def test_missing_archive_can_never_supply_replacement_text():
    with pytest.raises(ValueError):
        compare(fixture(), bad_suffix=True)
    stats = compare(fixture(), available=False, bad_suffix=True)
    assert stats["paired"] == stats["errors"] == stats["slow"] == 1
    assert stats["shortened"] == stats["removed"] == stats["editable"] == 0


@pytest.mark.parametrize("hide", ["failure", "slow", "conflict"])
def test_eval_independently_rejects_lost_or_added_evidence(monkeypatch, hide):
    body = fixture(hide == "conflict")
    drop = {"failure": 0, "slow": 31, "conflict": 30}[hide]
    full = audit.log_preview.select(body, 64)
    # Ensure the bad candidate is actually smaller even with row numbering.
    chosen = tuple(i for i in (0, 30, 31, 63) if i != drop)
    wrong = audit.log_preview.Page(full.fingerprint, chosen, full.count)
    monkeypatch.setattr(audit, "_selected", lambda *args: wrong)
    with pytest.raises(ValueError, match="protected"):
        compare(body)


def test_record_uses_call_coordinates_and_keeps_nonfrontend_costs(monkeypatch, capsys):
    body = fixture()
    sample = {"tool_calls": [{"tool_call_id": f"fixture-{i}"} for i in (1, 2, 3)]}
    old = deepcopy(sample)
    messages = [
        {"role": "tool", "content": msg, "tool_call_id": f"fixture-{i}"}
        for i, msg in [(3, HEADER + body + FOOTER), (1, "other"), (2, "not logs")]
    ]
    calls = [
        {"call": n, "tool": "fetch_pod_logs" if n != 2 else "another", "matched": True, "uses": n}
        for n in (1, 2, 3)
    ]

    def events(data, *, log_args):
        log_args[3] = PARAMS
        return [{"call": 3}]

    monkeypatch.setattr(audit.trajectory_cost, "sources", lambda _: ["fake"])
    monkeypatch.setattr(audit.holmes_io, "read_response", lambda _: sample)
    monkeypatch.setattr(audit.trajectory, "observation_events", events)
    monkeypatch.setattr(audit.trajectory_cost, "audit", lambda _: (None, calls))
    monkeypatch.setattr(audit.holmes_io, "history", lambda _: messages)
    monkeypatch.setattr(audit.log_pages, "validated_pages", lambda *_: [({"call": 3}, body, FOOTER, None)])
    monkeypatch.setattr(audit.log_pages, "archived_output", lambda *_: True)
    audit.main([])
    output = capsys.readouterr().out
    assert not any(word in output for word in ("private", "fixture", "same", "other"))
    result = json.loads(output)
    n = len(messages[0]["content"].encode())
    assert result["all_logs"] == {"runs": 1, "logs": 2, "before": n + 5, "carried": 3 * n + 5}
    assert len(result["frontend"]) == len(audit.MODES) * len(audit.TARGETS)
    assert all(r["before"] == n and r["carried"] == 3 * n for r in result["frontend"])
    assert sample == old


def test_do_not_print_arbitrary_parse_errors(monkeypatch, capsys):
    def broken(*a, **kwargs):
        raise ValueError("private entry")

    monkeypatch.setattr(audit, "evaluate", broken)
    with pytest.raises(SystemExit):
        audit.main([])
    out = capsys.readouterr()
    assert not out.out and "private entry" not in out.err
