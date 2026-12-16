"""End-to-end coach reports with synthetic replies only. The archive always lives in tmp_path."""

import json

import pytest
from test_coach_followup import _private, tag_history
from test_coach_followup_cli import _write, _zero
from test_endpoint_query import BAD_IP, IP, query
from test_endpoint_retry import BOTH
from test_service_targets_history import FRONT, history
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import coach_followup as cli
from scripts import trajectory_cost
from triage import service_targets


def _calls(*, partial=False, **settings):
    service, page = history(**settings)["tool_calls"]
    if partial:
        data = json.loads(page["result"]["data"])
        data["results"][1]["p"] = []
        page["result"]["data"] = json.dumps(data)
    return [result(c["result"]["data"], c["result"]["params"], name=c["tool_name"]) for c in (service, page)]


def followup(*, shared=False, future=False, **settings):
    """Recover a complete Service page and a single reply to one or two bad EndpointSlice projections."""
    service, page = _calls(**settings)
    errors = [query(IP, err=BAD_IP)]
    if shared:
        errors.append(query(BOTH, err=BAD_IP))
    turns = ([page], [service]) if future else ([service], [page])
    return tag_history(_raw(errors, *turns))


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize("app", [FRONT, "cartservice"])
def test_same_field_evidence_can_have_different_port_and_selector_results(tmp_path, swapped, app):
    raw = followup(swapped=swapped, app=app)
    path = _write(tmp_path, raw)
    original = path.read_bytes()
    baseline = cli.report(archive=path)
    assert "service_targets" not in baseline
    assert baseline["summary"]["evidence_links"] == {"endpoint_fields": 1}
    report = cli.report(archive=path, with_targets=True)
    targets = report.pop("service_targets")
    assert report == baseline and path.read_bytes() == original
    summary = targets["summary"]
    assert summary["links"] == summary["linked_nonempty"] == 1 and summary["shared_replies"] == 0
    assert summary["pages_with_target"] == int(not swapped)
    assert summary["groups_with_target_and_different_selector"] == int(not swapped and app != FRONT)
    (expected,) = service_targets.inspect(raw, with_members=True)["rows"]
    assert expected["page_counts"]["joint_ready"] == 1
    assert summary["pages_with_mapping"] == summary["assessed_pages"] == 1
    assert summary["pages_with_evidence"] == {
        "address_entries": 1,
        "slices_with_ports": 1,
        "ready_addressed": 1,
        "joint_ready": 1,
    }
    assert targets["runs"] == {
        path.stem: {
            "state": "ready",
            "rows": [{**expected, "sources": [{"call": 1, "evidence": "endpoint_fields"}]}],
        }
    }
    (item,) = expected["items"]
    assert item["service_calls"] == [2] and item["counts"]["target_ready"] == int(not swapped)
    assert item["selector"] == ("different" if app != FRONT else "matches")


@pytest.mark.parametrize("reverse", [True, False])
def test_one_reply_can_serve_different_targets_without_double_counting(tmp_path, reverse):
    raw = followup(shared=True, partial=True)
    if reverse:
        raw["tool_calls"].reverse()
    path = _write(tmp_path, raw)
    targets = cli.report(archive=path, with_targets=True)["service_targets"]
    summary = targets["summary"]
    assert summary["links"] == 2
    assert summary["shared_replies"] == summary["linked_nonempty"] == summary["pages_with_target"] == 1
    (row,) = targets["runs"][path.stem]["rows"]
    assert (row["call"], row["turn"], row["visible_from"]) == (1 if reverse else 4, 3, 4)
    assert [(s["call"], s["evidence"]) for s in row["sources"]] == (
        [(3, "endpoint_partial"), (4, "endpoint_fields")]
        if reverse
        else [(1, "endpoint_fields"), (2, "endpoint_partial")]
    )
    assert row["items"][0]["service_calls"] == [2 if reverse else 3]


def test_service_read_after_the_retry_cannot_supply_an_earlier_mapping(tmp_path):
    path = _write(tmp_path, followup(future=True))
    targets = cli.report(archive=path, with_targets=True)["service_targets"]
    (row,) = targets["runs"][path.stem]["rows"]
    (item,) = row["items"]
    assert row["call"] == 2 and item["mapping"] == "no_service" and item["counts"] is None
    assert targets["summary"]["linked_nonempty"] == 1 and targets["summary"]["pages_with_target"] == 0


def test_use_only_replies_to_requests_issued_after_the_hint(tmp_path):
    service, page = _calls()
    raw = tag_history(_raw([service], [query(IP, err=BAD_IP), page]))
    assert service_targets.inspect(raw)["rows"][0]["items"][0]["counts"]["target_ready"] == 1
    path = _write(tmp_path, raw)
    targets = cli.report(archive=path, with_targets=True)["service_targets"]
    assert targets["summary"]["links"] == targets["summary"]["pages_with_target"] == 0
    assert targets["runs"][path.stem]["rows"] == []


def test_same_archive_number_in_two_investigations_is_two_replies(tmp_path):
    for i in range(len(trajectory_cost.FILES)):
        _write(tmp_path, followup(shared=True, swapped=bool(i)) if i < 2 else _zero(), i)
    summary = cli.report(archive=tmp_path, with_targets=True)["service_targets"]["summary"]
    assert summary["links"] == 4 and summary["shared_replies"] == summary["linked_nonempty"] == 2
    assert summary["pages_with_target"] == 1


@pytest.mark.parametrize("enabled", [False, True])
def test_cli_only_exports_controlled_evidence_when_requested(tmp_path, capsys, enabled):
    path = _write(tmp_path, followup(shared=True))
    out = tmp_path / "private-report.json"
    flags = ["--service-targets"] if enabled else []
    args = ["--archive", str(path), *flags, "--out", str(out)]
    assert cli.main(args) == 0
    captured = capsys.readouterr()
    text = out.read_text(encoding="utf8")
    result = json.loads(text)
    assert ("service_targets" in result) is enabled
    assert result == cli.report(archive=path, with_targets=enabled)
    for output in (text, captured.out, captured.err):
        _private(output)
        for value in ("192.0.2.", "8080", "9090", "targetPort", ".spec.", "kubernetes.io", str(tmp_path)):
            assert value not in output
    with pytest.raises(SystemExit):
        cli.main(args)
    assert out.read_text(encoding="utf8") == text


@pytest.mark.parametrize("failure", ["missing", "arrival", "sent"])
def test_do_not_drop_a_link_or_guess_the_corresponding_reply(tmp_path, monkeypatch, failure):
    raw = followup()
    path = _write(tmp_path, raw)
    actual = service_targets.inspect(raw, with_members=True)
    if failure == "missing":
        actual["rows"].clear()
    else:
        row = actual["rows"][0]
        row["turn" if failure == "sent" else "visible_from"] += 1
    monkeypatch.setattr(service_targets, "inspect", lambda *args, **kwargs: actual)
    out = tmp_path / "mismatched.json"
    with pytest.raises(SystemExit):
        cli.main(["--archive", str(path), "--out", str(out), "--service-targets"])
    assert not out.exists()


def test_complete_flat_address_field_is_not_a_service_target(tmp_path):
    from test_endpoint_query import ADDRESS, OK

    path = _write(tmp_path, tag_history(_raw([query(IP, err=BAD_IP)], [query(ADDRESS, OK)])))
    summary = cli.report(archive=path, with_targets=True)["service_targets"]["summary"]
    assert summary["linked_nonempty"] == summary["assessed_pages"] == 1
    assert summary["pages"] == {"unsupported": 1}
    assert summary["pages_with_mapping"] == summary["pages_with_target"] == 0
    assert summary["pages_with_evidence"]["address_entries"] == 1
    assert summary["pages_with_evidence"]["joint_ready"] == 0
