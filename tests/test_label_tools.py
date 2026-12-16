"""Exercise the offline labeling boundary with locally generated review batches only."""

import json
from pathlib import Path

import pytest
from test_query_comparison import entry
from test_review_pairs import save
from test_review_tool_localization import _batch
from test_tool_localization_query import _raw, _table

from scripts import review_pairs as pairs
from scripts import trajectory_review as review
from triage.holmes_io import read_response
from triage.reviewer import digest

_CLAIM = "private-final-diagnosis"
_THOUGHT = "private-proposed-repair"
_PRIVATE = "private-control-value"


@pytest.fixture
def app(tmp_path, monkeypatch):
    from scripts import label_tools

    template = tmp_path / "template.html"
    template.write_text(
        '<!doctype html><script type="application/json"><!--BLIND_DATA--></script>', encoding="utf8"
    )
    monkeypatch.setattr(label_tools, "TEMPLATE", template)
    return label_tools


def _prepare(root, *, evidence=True):
    raw = _raw([_table(), entry(expr=".metadata.name", rows=1)], [_table()])
    raw["tool_calls"].reverse()
    raw["messages"][2]["content"] = _THOUGHT
    claim = {"object": "shippingservice", "mechanism": "app", "cause": _CLAIM}
    raw["result"] = raw["messages"][-1]["content"] = json.dumps({"root_causes": [claim]})
    src, batch, ticket = _batch(root, raw)
    full, sheet = root / "full", root / "standalone"
    pairs.prepare(batch, full, source=src, tool_evidence=evidence)
    sheet.mkdir()
    for name in ("private.json", "first-errors.json"):
        (sheet / name).write_bytes((full / name).read_bytes())
    return sheet, src, ticket


@pytest.fixture
def sample(tmp_path):
    return _prepare(tmp_path)


def _rebind(sheet, key):
    labels = read_response(sheet / "first-errors.json")
    labels["batch"] = digest(key)
    save(sheet / "private.json", key)
    save(sheet / "first-errors.json", labels)


def _args(sheet, src, out):
    return [str(sheet), "--source", str(src), "--out", str(out)]


def _reject(app, sheet, src, capsys):
    out = sheet.parent / "must-not-exist.html"
    with pytest.raises(SystemExit) as exc:
        app.main(_args(sheet, src, out))
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    text = captured.out + captured.err
    for secret in (_PRIVATE, _CLAIM, _THOUGHT, str(src), "FL01-r1.json", "Traceback"):
        assert secret not in text


def test_independent_sheet_preserves_every_call_and_omits_predictions_and_final_claims(sample, app):
    sheet, src, ticket = sample
    private = read_response(sheet / "private.json")
    data = app.collect(sheet, src)
    assert set(data) == {"batch", "runs"}
    assert data["batch"] == digest(private)
    assert data["runs"].keys() == {ticket}
    run = data["runs"][ticket]
    assert set(run) == {"turns", "events"} and run["turns"] == 3
    assert sorted((e["call"], e["turn"], e["visible_from"]) for e in run["events"]) == [
        (1, 2, 3),
        (2, 1, 2),
        (3, 1, 2),
    ]
    text = json.dumps(data, allow_nan=False)
    for token in (
        _CLAIM,
        _THOUGHT,
        "root_causes",
        "FL01",
        "suspects",
        "tool_evidence",
        "first_visible",
        "baseline",
        "arms",
        "grades",
        private["runs"][ticket]["original"],
    ):
        assert token not in text


@pytest.mark.parametrize("field", ["suspects", "tool_evidence", "arms"])
def test_changing_bound_private_predictions_or_grading_cannot_change_visible_events(sample, app, field):
    sheet, src, ticket = sample
    before = app.collect(sheet, src)
    key = read_response(sheet / "private.json")
    row = key["runs"][ticket]
    if field == "suspects":
        row["suspects"] = [{"call": 2, "turn": 1, "visible_from": 2, "code": "invalid_log_arguments"}]
    elif field == "tool_evidence":
        row["tool_evidence"] = {"state": "ready", "first": [], "first_visible": []}
    else:
        row["arms"][_PRIVATE] = dict(row["arms"]["baseline"], request_reserved=True)
    _rebind(sheet, key)
    after = app.collect(sheet, src)
    assert after["batch"] == digest(key) != before["batch"]
    assert after["runs"] == before["runs"]


def test_cli_embeds_only_the_collected_data_and_never_replaces_an_existing_page(sample, app, tmp_path):
    sheet, src, _ = sample
    out = tmp_path / "page.html"
    args = _args(sheet, src, out)
    assert app.main(args) == 0
    page = out.read_text(encoding="utf8")
    assert "<!--BLIND_DATA-->" not in page
    embedded = page.split('type="application/json">', 1)[1].split("</script>", 1)[0]
    assert json.loads(embedded) == app.collect(sheet, src)
    out.write_bytes(b"independent reviewer notes")
    with pytest.raises(SystemExit) as exc:
        app.main(args)
    assert exc.value.code == 2 and out.read_bytes() == b"independent reviewer notes"


@pytest.mark.parametrize("damage", ["stale", "missing", "extra", "filled", "false", "extra_field"])
def test_only_a_complete_blank_and_bound_first_error_sheet_is_accepted(sample, app, capsys, damage):
    sheet, src, ticket = sample
    path = sheet / "first-errors.json"
    labels = read_response(path)
    if damage == "stale":
        labels["batch"] = "0" * 64
    elif damage == "missing":
        del labels["first_errors"][ticket]
    elif damage == "extra":
        labels["first_errors"]["f" * 32] = None
    elif damage == "extra_field":
        labels["answer"] = _PRIVATE
    else:
        labels["first_errors"][ticket] = False if damage == "false" else {"kind": "none"}
    save(path, labels)
    _reject(app, sheet, src, capsys)


def test_v1_cannot_supply_the_required_call_coordinates(tmp_path, app, capsys):
    sheet, src, _ = _prepare(tmp_path, evidence=False)
    _reject(app, sheet, src, capsys)


@pytest.mark.parametrize("damage", ["changed", "malformed", "missing"])
def test_unbound_source_never_publishes_a_partial_page(sample, app, capsys, damage):
    sheet, src, _ = sample
    path = src / "FL01-r1.json"
    if damage == "changed":
        save(path, dict(read_response(path), prompt=_PRIVATE))
    elif damage == "malformed":
        path.write_text("{" + _PRIVATE, encoding="utf8")
    else:
        path.unlink()
    _reject(app, sheet, src, capsys)


@pytest.mark.parametrize(
    "name", ["../FL01-r1.json", r"..\FL01-r1.json", "sub/FL01-r1.json", "unsafe.json", "FL01-r0.json"]
)
def test_a_matching_record_digest_cannot_authorize_an_unsafe_source_name(sample, app, capsys, name):
    sheet, src, ticket = sample
    # Every attempted reference points to the same genuine synthetic content within tmp_path.
    target = src / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((src / "FL01-r1.json").read_bytes())
    key = read_response(sheet / "private.json")
    key["runs"][ticket]["source"] = name
    _rebind(sheet, key)
    _reject(app, sheet, src, capsys)


@pytest.mark.parametrize("part", ["sheet", "source", "private", "labels", "record"])
def test_symlinks_are_refused_even_if_the_target_would_be_valid(sample, app, capsys, monkeypatch, part):
    sheet, src, _ = sample
    target = {
        "sheet": sheet,
        "source": src,
        "private": sheet / "private.json",
        "labels": sheet / "first-errors.json",
        "record": src / "FL01-r1.json",
    }[part]
    # Exercise the link check even on Windows hosts without symlink creation privileges.
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == target or original(self))
    _reject(app, sheet, src, capsys)


def test_unavailable_history_retains_its_ticket_alongside_a_complete_record(app, tmp_path):
    src, batch, sheet = tmp_path / "src", tmp_path / "batch", tmp_path / "blind"
    src.mkdir()
    save(src / "FL01-r1.json", _raw([_table()]))
    save(src / "FL01-r2.json", {"record_only": True})
    review.prepare(src, batch)
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    key = read_response(sheet / "private.json")
    by_name = {row["source"]: ticket for ticket, row in key["runs"].items()}
    runs = app.collect(sheet, src)["runs"]
    assert runs.keys() == key["runs"].keys()
    assert runs[by_name["FL01-r2.json"]] is None
    assert runs[by_name["FL01-r1.json"]]["turns"] == 2


@pytest.mark.parametrize("field,value", [("turns", 2), ("call_turns", [1, 1, 2]), ("call_turns", [2, True, 1])])
def test_rebinding_the_sheet_cannot_override_source_coordinates(sample, app, capsys, field, value):
    sheet, src, ticket = sample
    key = read_response(sheet / "private.json")
    key["runs"][ticket][field] = value
    _rebind(sheet, key)
    _reject(app, sheet, src, capsys)


@pytest.mark.parametrize("markers", [0, 2])
def test_template_must_have_a_single_data_slot(sample, app, capsys, markers):
    sheet, src, _ = sample
    app.TEMPLATE.write_text(_PRIVATE + "<!--BLIND_DATA-->" * markers, encoding="utf8")
    _reject(app, sheet, src, capsys)


def test_embedded_json_cannot_end_its_own_script_tag(app):
    payload = {"synthetic": "before </script><p>& after"}
    html = app.render(payload)
    assert html.count("</script>") == 1
    embedded = html.split('type="application/json">', 1)[1].split("</script>", 1)[0]
    assert not any(char in embedded for char in "<>&")
    assert json.loads(embedded) == payload


def test_real_offline_page_roundtrips_a_turn_and_call_judgement(tmp_path):
    from scripts import label_tools

    sheet, src, ticket = _prepare(tmp_path)
    out = tmp_path / "blind.html"
    assert label_tools.main(_args(sheet, src, out)) == 0
    html = out.read_text(encoding="utf8")
    assert 'lang="zh-CN"' in html and "default-src 'none'" in html
    assert html.count('<script id="data" type="application/json">') == 1
    assert label_tools.MARKER not in html
    for forbidden in (
        _THOUGHT,
        _CLAIM,
        "FL01",
        "tool_evidence",
        "suspects",
        "innerHTML",
        "localStorage",
        "sessionStorage",
        "fetch(",
        "XMLHttpRequest",
        "https://",
        "<script src",
        "http://",
    ):
        assert forbidden not in html
    data = json.loads(html.split('type="application/json">', 1)[1].split("</script>", 1)[0])
    assert data == label_tools.collect(sheet, src)
    marks = {"batch": data["batch"], "first_errors": {ticket: {"kind": "tool", "turns": [1, 1], "calls": [3]}}}
    save(tmp_path / "labels.json", marks)
    results = tmp_path / "results"
    summary = pairs.score(sheet, None, results, first_errors=tmp_path / "labels.json")
    assert summary["arms"]["baseline"]["paired"] == 0
    report = read_response(results / "tool-localization.json")
    assert report["in_interval"] == 1 and report["call_metrics"]["exact"] == 1
