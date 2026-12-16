"""Synthetic investigations only. The existing query counts are independent of Service attribution."""

import json

import pytest
from test_service_targets_history import _service, history

from scripts import endpoint_evidence_review as review
from scripts import trajectory_cost
from triage import service_targets


def _record(**kwargs):
    raw = history(**kwargs)
    for message in raw["messages"]:
        message["token_count"] = 1
    usage = dict.fromkeys(trajectory_cost.FIELDS, 0)
    raw.update(
        usage,
        num_compactions=0,
        num_llm_calls=sum(m["role"] == "assistant" for m in raw["messages"]),
        metadata={"usage": usage, "tokens": {"tools_tokens": 2}},
    )
    return raw


def test_per_group_totals_do_not_conflate_slices_selectors_or_unverified_targets(tmp_path, monkeypatch, capsys):
    cases = [_record(), _record(app="paymentservice"), _record(swapped=True), _record(ports="partial")]
    names = trajectory_cost.FILES[: len(cases)]
    monkeypatch.setattr(trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(trajectory_cost, "FILES", names)
    for name, raw in zip(names, cases, strict=True):
        (tmp_path / name).write_text(json.dumps(raw), encoding="utf8")
    baseline = review.reproduce()
    path = tmp_path / "report.json"
    assert review.main(["--out", str(path), "--service-targets"]) == 0
    source = path.read_text(encoding="utf8")
    result = json.loads(source)
    extra = result.pop("service_targets")
    assert result == baseline and baseline["counts"]["nonempty"] == 4
    assert extra["summary"] == {
        "investigations": {"ready": 4},
        "linked_nonempty": 4,
        "pages": {"checked": 4},
        "service_groups": 4,
        "mappings": {"verified": 3, "incomplete": 1},
        "members": {"ready_addressed": 3, "target_ready": 2, "target_other": 1, "target_unresolved": 0},
        "pages_with_target": 2,
        "groups_with_target": 2,
        "groups_with_target_and_different_selector": 1,
    }
    console = json.loads(capsys.readouterr().out)
    assert "runs" not in console and console["service_targets"] == extra["summary"]
    assert all(t not in source for t in ("192.0.2.", "8080", "9090", ".metadata", "private-", "tool_call_id"))
    with pytest.raises(SystemExit):
        review.main(["--service-targets", "--out", str(path)])
    assert path.read_text(encoding="utf8") == source
    monkeypatch.setattr(trajectory_cost, "DEFAULT", tmp_path / names[0])
    with pytest.raises(ValueError):
        review.reproduce(with_targets=True)


@pytest.mark.parametrize(
    "other,state", [("different", "conflict"), ("unresolved", "unresolved"), ("absent", "verified")]
)
def test_multiple_service_observations_retain_the_exact_port_sources(other, state):
    raw = history()
    request, reply, archive = _service("private-later", ports=other)
    raw["messages"][2:2] = [request, reply]
    raw["tool_calls"].append(archive)
    (row,) = service_targets.inspect(raw)["rows"]
    (item,) = row["items"]
    assert item["mapping"] == state
    assert [c["call"] for c in item["service_checks"] if c["ports"] == "matches"] == [1]
    assert bool(item["counts"]) == (state == "verified")


def test_invalid_chronology_is_distinct_from_no_supported_projection():
    assert service_targets.inspect({**history(), "num_compactions": 1})["state"] == "abstain"
    assert service_targets.inspect(None)["state"] == "abstain"
