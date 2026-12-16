"""A visible claim can be contradicted by either page, but the two questions differ."""

import json
from datetime import UTC

import pytest
from test_log_funnel import POD, STAMP, page
from test_log_retained_repro import _API

from scripts import log_retained_trial as trial
from triage.log_preview import split_output


def _independent(api, params, wire, *, clock):
    rows = [line.split(" ", 2)[-1] for line in wire.splitlines()]
    _, text = page(total=len(rows), available=len(rows), limit=params["limit"], include=None, exclude=None)
    _, footer = split_output(text)
    footer = footer.replace(STAMP, clock.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")).replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
        f"{params['start_time']} (UTC) to {params['end_time']} (UTC)",
    )
    return params, "success", "\n".join(rows[-params["limit"] :]) + "\n" + footer


@pytest.fixture
def synthetic(monkeypatch):
    capture = trial.retained.capture
    monkeypatch.setattr(trial.pinned, "_load", lambda source: None)
    monkeypatch.setattr(trial.stages, "POD", POD)
    monkeypatch.setattr(trial.stages, "render_wire", _independent)
    monkeypatch.setattr(trial.retained, "capture", lambda api, wire, **kwargs: capture(_API(), wire, **kwargs))


def test_which_input_contains_the_positive_counterexample(synthetic, monkeypatch):
    seen = []
    plan = trial._plan

    def decide(first, ceiling):
        seen.append(first)
        return plan(first, ceiling)

    monkeypatch.setattr(trial, "_plan", decide)
    result = trial.reproduce(None)
    assert len(seen) == len(result["cases"]) == 9
    assert seen[0] == seen[1] == seen[2] == seen[3]
    assert "synthetic detail" not in str(seen[:4])
    expected = {
        "neither": (False, False),
        "both": (True, True),
        "first_only": (True, False),
        "later_only": (False, True),
    }
    for name, (early, later) in expected.items():
        case = result["cases"][name]
        assert (case["initial_pair"], case["later_pair"]) == (early, later)
        assert case["new_original_rows"] == 2 and case["second_limit"] == 3
        assert case["first"]["draft"] == "log_limits" and case["first"]["citations"] == [1]
        for arm, found in (("expanded", early), ("refetched", later)):
            check = case[arm]
            assert check["draft"] == ("visible_log_conflict" if found else None)
            assert check["citations"] == check["pages_with_500"] == ([2] if found else [])
            assert check["witness"] == (
                {"call": 2, "visible_from": 3, "error_line": 1, "completion_line": 2} if found else None
            )
    text = json.dumps(result, ensure_ascii=False)
    for private in (
        POD,
        "synthetic-id",
        "synthetic-session",
        "synthetic detail",
        "synthetic heartbeat",
        "different-request",
        "request error",
        "http.req",
        "日志无错误",
        "00:02:",
        "server",
    ):
        assert private not in text


def test_cross_page_or_unpaired_completion_does_not_rewrite_a_clean_log_claim(synthetic):
    results = trial.reproduce(None)["cases"]
    for name in ("different_requests", "different_sessions", "completion_only", "split_across_pages"):
        for arm in ("refetched", "expanded"):
            assert results[name][arm]["draft"] is None
            assert results[name][arm]["witness"] is None
    assert results["split_across_pages"]["refetched"]["pages_with_500"] == [2]
    assert results["completion_only"]["expanded"]["pages_with_500"] == [2]
    assert results["still_limited"]["new_original_rows"] == 1
    for arm in ("refetched", "expanded"):
        item = results["still_limited"][arm]
        assert item["pages_with_500"] == [2]
        assert item["draft"] == "log_limits" and item["citations"] == [1, 2]
        assert item["witness"] is None


@pytest.mark.parametrize("bad", ["footer", "status", "wider", "clock", "other_body", "ordinal"])
def test_inconsistent_arm_fails_before_issuing_a_review(synthetic, monkeypatch, bad):
    if bad == "ordinal":
        capture = trial.retained.capture

        def tamper(*args, **kwargs):
            return capture(*args, **kwargs) | {"expanded_rows": (2, 1, 3)}

        monkeypatch.setattr(trial.retained, "capture", tamper)
    else:

        def changed(*args, **kwargs):
            p, status, text = _independent(*args, **kwargs)
            if bad == "status":
                return p, "error", text
            if bad == "wider":
                return {**p, "limit": 20}, status, text
            before, after = {
                "clock": ("00:02:05Z", "00:02:00Z"),
                "footer": ("all 3 logs", "all 5 logs"),
                "other_body": ("synthetic idle", "changed"),
            }[bad]
            assert before in text
            return p, status, text.replace(before, after)

        monkeypatch.setattr(trial.stages, "render_wire", changed)
    monkeypatch.setattr(trial, "_review", lambda *_: pytest.fail("reviewed a broken comparison"))
    with pytest.raises(ValueError):
        trial._trial(None, "pair", "quiet", 3)


def test_trial_cli_writes_counts_only_and_never_replaces_a_file(synthetic, tmp_path):
    out = tmp_path / "counts.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    assert trial.main(args) == 0
    raw = out.read_bytes()
    assert json.loads(raw) == trial.reproduce(None)
    with pytest.raises(SystemExit):
        trial.main(args)
    assert raw == out.read_bytes()
